# -*- coding: utf-8 -*-
"""Reusable monochrome widgets for the WeChatBot desktop UI."""
from __future__ import annotations

import hashlib
from typing import Any, Callable, Iterable

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPropertyAnimation,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ui.icons import IconLabel, apply_button_icon, icon, icon_pixmap, logo_pixmap
from ui.theme import theme


# --------------------------------------------------------------------------- helpers
def repolish(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_prop(widget: QWidget, name: str, value: Any) -> None:
    widget.setProperty(name, value)
    repolish(widget)


def make_label(
    text: str = "",
    object_name: str = "",
    *,
    wrap: bool = False,
    selectable: bool = False,
    alignment: Qt.AlignmentFlag | None = None,
    max_width: int | None = None,
) -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    if wrap:
        label.setWordWrap(True)
    if selectable:
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if alignment is not None:
        label.setAlignment(alignment)
    if max_width:
        label.setMaximumWidth(max_width)
    return label


def elide_text(text: str, limit: int = 40) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def hline(object_name: str = "divider") -> QFrame:
    line = QFrame()
    line.setObjectName(object_name)
    line.setFixedHeight(1)
    return line


def clear_layout(layout: Any) -> None:
    if layout is None:
        return
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        child_layout = item.layout()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif child_layout is not None:
            clear_layout(child_layout)


# --------------------------------------------------------------------------- buttons
class AppButton(QPushButton):
    """QPushButton with a theme-aware icon and a semantic variant."""

    def __init__(
        self,
        text: str = "",
        variant: str = "secondary",
        *,
        icon_name: str | None = None,
        icon_tone: str = "primary",
        icon_size: int = 16,
        parent: QWidget | None = None,
        object_name: str | None = None,
        height: int = 36,
    ) -> None:
        super().__init__(text, parent)
        self.setProperty("variant", variant)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if object_name:
            self.setObjectName(object_name)
        if height:
            self.setMinimumHeight(height)
        self._icon_name: str | None = None
        self._icon_tone = icon_tone
        self._icon_size = icon_size
        if icon_name:
            self.set_theme_icon(icon_name, icon_tone, icon_size)
        else:
            self.setIconSize(QSize(icon_size, icon_size))
        self._theme_connected = False
        try:
            theme.changed.connect(self._on_theme_changed)
            self._theme_connected = True
        except Exception:
            pass
        self.destroyed.connect(self._disconnect_theme)

    def _disconnect_theme(self, *_args: Any) -> None:
        if self._theme_connected:
            try:
                theme.changed.disconnect(self._on_theme_changed)
            except Exception:
                pass
            self._theme_connected = False

    def set_theme_icon(self, name: str | None, tone: str | None = None, size: int | None = None) -> None:
        self._icon_name = name
        if tone is not None:
            self._icon_tone = tone
        if size is not None:
            self._icon_size = size
            self.setIconSize(QSize(size, size))
        if name:
            apply_button_icon(self, name, self._icon_tone, self._icon_size)
        else:
            self.setIcon(icon("circle-dot", theme.c("text"), self._icon_size))
            self.setIconSize(QSize(self._icon_size, self._icon_size))

    def _on_theme_changed(self) -> None:
        if self._icon_name:
            apply_button_icon(self, self._icon_name, self._icon_tone, self._icon_size)


class IconButton(AppButton):
    def __init__(
        self,
        icon_name: str,
        tooltip: str = "",
        *,
        tone: str = "secondary",
        size: int = 18,
        icon_size: int = 18,
        checkable: bool = False,
        parent: QWidget | None = None,
        object_name: str = "iconButton",
    ) -> None:
        super().__init__("", "ghost", icon_name=icon_name, icon_tone=tone, icon_size=icon_size, parent=parent, object_name=object_name, height=0)
        self.setFixedSize(size + 14, size + 14)
        self.setToolTip(tooltip)
        self.setCheckable(checkable)
        self.setProperty("variant", "ghost")


class ToggleSwitch(QAbstractButton):
    """iOS-style monochrome toggle with a short sliding animation."""

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(42, 24)
        self._offset = 1.0 if checked else 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(130)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._on_toggled)
        theme.changed.connect(self.update)

    def _on_toggled(self, checked: bool) -> None:
        self._animation.stop()
        self._animation.setStartValue(self._offset)
        self._animation.setEndValue(1.0 if checked else 0.0)
        self._animation.start()

    def _on_anim(self, value: Any) -> None:
        try:
            self._offset = float(value)
        except Exception:
            pass
        self.update()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width, height = self.width(), self.height()
        radius = height / 2
        if self.isChecked():
            track = QColor(theme.c("accent"))
            knob = QColor(theme.c("accent_text"))
        else:
            track = QColor(theme.c("border_strong"))
            knob = QColor(theme.c("bg_elevated"))
        if not self.isEnabled():
            track.setAlpha(100)
            knob.setAlpha(150)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(0, 0, width, height, radius, radius)
        knob_size = height - 6
        x = 3 + (width - height) * self._offset
        painter.setBrush(knob)
        painter.drawEllipse(int(x), 3, knob_size, knob_size)
        painter.end()


class Avatar(QWidget):
    """Monochrome circular avatar with a stable shade derived from the name."""

    def __init__(self, name: str = "?", size: int = 36, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._name = (name or "?").strip() or "?"
        self._size = size
        self.setFixedSize(size, size)
        theme.changed.connect(self.update)

    def set_name(self, name: str) -> None:
        self._name = (name or "?").strip() or "?"
        self.update()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        digest = hashlib.md5(self._name.encode("utf-8")).digest()[0]
        dark = digest % 3 != 0
        if theme.is_dark:
            dark = not dark
        if dark:
            bg = QColor(theme.c("accent"))
            fg = QColor(theme.c("accent_text"))
        else:
            bg = QColor(theme.c("bg_active"))
            fg = QColor(theme.c("text"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawEllipse(0, 0, self._size, self._size)
        glyph = self._name[0].upper()
        font = QFont(self.font())
        font.setPixelSize(max(12, int(self._size * 0.42)))
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(fg)
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, glyph)
        painter.end()


class LogoMark(QLabel):
    def __init__(self, size: int = 30, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self.setPixmap(logo_pixmap(size))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)


# --------------------------------------------------------------------------- layout widgets
class PageHeader(QWidget):
    def __init__(
        self,
        title: str,
        subtitle: str = "",
        *,
        parent: QWidget | None = None,
        actions: list[QWidget] | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(4)
        self.title_label = make_label(title, "pageTitle")
        text_col.addWidget(self.title_label)
        self.subtitle_label = make_label(subtitle, "pageSubtitle", wrap=True)
        self.subtitle_label.setVisible(bool(subtitle))
        text_col.addWidget(self.subtitle_label)
        layout.addLayout(text_col, 1)
        self.actions_layout = QHBoxLayout()
        self.actions_layout.setContentsMargins(0, 0, 0, 0)
        self.actions_layout.setSpacing(8)
        layout.addLayout(self.actions_layout)
        if actions:
            for action in actions:
                self.actions_layout.addWidget(action)

    def set_title(self, title: str) -> None:
        self.title_label.setText(title)

    def set_subtitle(self, subtitle: str) -> None:
        self.subtitle_label.setText(subtitle)
        self.subtitle_label.setVisible(bool(subtitle))

    def add_action(self, widget: QWidget) -> None:
        self.actions_layout.addWidget(widget)


class SectionHeader(QWidget):
    def __init__(self, title: str, hint: str = "", *, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        layout.addWidget(make_label(title, "sectionTitle"))
        if hint:
            layout.addWidget(make_label(hint, "hint", wrap=True))


class ScrollPage(QWidget):
    """A page with a consistent title header and a scrollable body."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        *,
        parent: QWidget | None = None,
        content_margins: tuple[int, int, int, int] = (32, 26, 32, 32),
        max_content_width: int = 1040,
    ) -> None:
        super().__init__(parent)
        self._max_content_width = max_content_width
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 26, 0)
        root.setSpacing(16)
        self.header = PageHeader(title, subtitle)
        root.addWidget(self.header)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("pageScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content = QWidget()
        self.content.setObjectName("pageContent")
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(*content_margins)
        self.content_layout.setSpacing(16)
        self._center_wrapper = QWidget()
        self._center_wrapper.setObjectName("pageContentWrap")
        self._center_layout = QHBoxLayout(self._center_wrapper)
        self._center_layout.setContentsMargins(0, 0, 0, 0)
        self._center_layout.addStretch(1)
        self._center_layout.addWidget(self.content, 1)
        self._center_layout.addStretch(1)
        self.scroll.setWidget(self._center_wrapper)
        root.addWidget(self.scroll, 1)

    def finalize_layout(self) -> None:
        """Center the content with a sensible maximum width."""
        self.content.setMaximumWidth(self._max_content_width)

    def add(self, widget: QWidget, stretch: int = 0) -> None:
        self.content_layout.addWidget(widget, stretch)

    def add_layout(self, layout: Any) -> None:
        self.content_layout.addLayout(layout)

    def add_stretch(self) -> None:
        self.content_layout.addStretch(1)


class EmptyState(QWidget):
    def __init__(
        self,
        icon_name: str,
        title: str,
        description: str = "",
        *,
        parent: QWidget | None = None,
        action: QWidget | None = None,
        compact: bool = False,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 40 if not compact else 24, 24, 40 if not compact else 24)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_holder = QFrame()
        icon_holder.setFixedSize(56 if not compact else 44, 56 if not compact else 44)
        icon_holder.setObjectName("emptyIcon")
        icon_holder.setStyleSheet(
            f"QFrame#emptyIcon {{ background: {theme.c('bg_subtle')}; border: 1px solid {theme.c('border_subtle')}; border-radius: {28 if not compact else 22}px; }}"
        )
        icon_holder.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        holder_layout = QHBoxLayout(icon_holder)
        holder_layout.setContentsMargins(0, 0, 0, 0)
        holder_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        holder_layout.addWidget(IconLabel(icon_name, "secondary", 24 if not compact else 20))
        layout.addWidget(icon_holder, 0, Qt.AlignmentFlag.AlignHCenter)
        title_label = make_label(title, "emptyTitle" if not compact else "cardTitle", alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(title_label)
        if description:
            desc = make_label(description, "emptyDesc", wrap=True, alignment=Qt.AlignmentFlag.AlignHCenter)
            desc.setMaximumWidth(440)
            layout.addWidget(desc, 0, Qt.AlignmentFlag.AlignHCenter)
        if action is not None:
            layout.addSpacing(6)
            layout.addWidget(action, 0, Qt.AlignmentFlag.AlignHCenter)
        self._icon_holder = icon_holder


class ElidedLabel(QLabel):
    """Single-line label that elides text to the available width instead of clipping."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = text or ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self.setText(self._full_text)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full_text = text or ""
        self.setToolTip(self._full_text if len(self._full_text) > 24 else "")
        self.update()

    def fullText(self) -> str:
        return self._full_text

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        metrics = QFontMetrics(self.font())
        color = self.palette().color(self.foregroundRole())
        painter.setPen(color)
        text = metrics.elidedText(self._full_text, Qt.TextElideMode.ElideRight, max(0, self.width() - 1))
        painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
        painter.end()


class ClickableFrame(QFrame):
    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class ChatListItem(ClickableFrame):
    def __init__(
        self,
        title: str,
        preview: str = "",
        time_text: str = "",
        *,
        icon_name: str = "message-circle",
        active: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("chatItem")
        self.setProperty("active", bool(active))
        self.setFixedHeight(52)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 6, 8, 6)
        layout.setSpacing(9)
        self.icon = IconLabel(icon_name, "secondary", 16)
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        self.title_label = ElidedLabel(title)
        self.title_label.setStyleSheet("font-size: 13px; font-weight: 500;")
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.preview_label = ElidedLabel(preview if preview else " ")
        self.preview_label.setObjectName("hint")
        self.preview_label.setStyleSheet("font-size: 11px;")
        self.preview_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        text_col.addWidget(self.title_label)
        text_col.addWidget(self.preview_label)
        layout.addLayout(text_col, 1)
        if time_text:
            self.time_label = QLabel(time_text)
            self.time_label.setObjectName("hint")
            self.time_label.setStyleSheet("font-size: 10px;")
            self.time_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
            self.time_label.setMinimumWidth(32)
            self.time_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            layout.addWidget(self.time_label, 0, Qt.AlignmentFlag.AlignTop)
        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_active(self, active: bool) -> None:
        set_prop(self, "active", bool(active))

    def update_content(self, title: str, preview: str, time_text: str = "") -> None:
        self.title_label.setText(title)
        self.preview_label.setText(preview if preview else " ")
        if hasattr(self, "time_label"):
            self.time_label.setText(time_text)


class SidebarStatusCard(ClickableFrame):
    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebarStatus")
        self.setFixedHeight(58)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 8, 10, 8)
        layout.setSpacing(9)
        self.dot_icon = IconLabel("circle-dot", "tertiary", 18)
        layout.addWidget(self.dot_icon)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.title_label = QLabel("Bot 未启动")
        self.title_label.setStyleSheet("font-size: 12px; font-weight: 600;")
        self.sub_label = QLabel("点击查看状态")
        self.sub_label.setObjectName("hint")
        self.sub_label.setStyleSheet("font-size: 10px;")
        col.addWidget(self.title_label)
        col.addWidget(self.sub_label)
        layout.addLayout(col, 1)
        self.chevron = IconLabel("chevron-right", "tertiary", 14)
        layout.addWidget(self.chevron)
        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_state(self, state: str, detail: str = "") -> None:
        colors = {
            "running": ("success", "Bot 运行中", detail or "微信自动回复已开启"),
            "starting": ("warning", "Bot 启动中", detail or "正在连接微信…"),
            "stopping": ("warning", "Bot 停止中", detail or "正在收尾…"),
            "error": ("danger", "Bot 异常", detail or "点击查看日志"),
            "stopped": ("tertiary", "Bot 未启动", detail or "点击查看状态"),
        }
        tone, title, sub = colors.get(state, colors["stopped"])
        self.dot_icon.set_icon("circle-dot" if state != "running" else "circle", tone)
        self.title_label.setText(title)
        self.sub_label.setText(elide_text(sub, 18))


class StatCard(QFrame):
    def __init__(
        self,
        icon_name: str,
        value: str,
        label: str,
        hint: str = "",
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.setMinimumHeight(112)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(17, 15, 17, 14)
        layout.setSpacing(5)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(IconLabel(icon_name, "secondary", 17))
        top.addStretch(1)
        layout.addLayout(top)
        self.value_label = make_label(value, "metricValue")
        layout.addWidget(self.value_label)
        self.label_label = make_label(label, "metricLabel")
        layout.addWidget(self.label_label)
        self.hint_label = make_label(hint, "hint")
        self.hint_label.setVisible(bool(hint))
        layout.addWidget(self.hint_label)

    def set_value(self, value: str, hint: str | None = None) -> None:
        self.value_label.setText(value)
        if hint is not None:
            self.hint_label.setText(hint)
            self.hint_label.setVisible(bool(hint))


class FormField(QWidget):
    """Label + optional hint + arbitrary control used by forms/dialogs."""

    def __init__(
        self,
        label: str,
        control: QWidget,
        hint: str = "",
        *,
        parent: QWidget | None = None,
        required: bool = False,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.label = make_label(label, "fieldLabel")
        layout.addWidget(self.label)
        layout.addWidget(control)
        self.hint_label = make_label(hint, "fieldHint", wrap=True)
        self.hint_label.setVisible(bool(hint))
        layout.addWidget(self.hint_label)
        self.control = control

    def set_error(self, message: str = "") -> None:
        if message:
            self.hint_label.setText(message)
            self.hint_label.setObjectName("errorText")
            self.hint_label.setVisible(True)
        else:
            self.hint_label.setObjectName("fieldHint")
        repolish(self.hint_label)


class ToggleRow(QWidget):
    changed = Signal(bool)

    def __init__(
        self,
        title: str,
        description: str = "",
        checked: bool = False,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(16)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        col.addWidget(make_label(title, "fieldLabel"))
        if description:
            desc = make_label(description, "fieldHint", wrap=True)
            col.addWidget(desc)
        layout.addLayout(col, 1)
        self.switch = ToggleSwitch(checked)
        self.switch.toggled.connect(self.changed.emit)
        layout.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)

    def isChecked(self) -> bool:
        return self.switch.isChecked()

    def setChecked(self, value: bool) -> None:
        self.switch.setChecked(bool(value))


class SearchField(QLineEdit):
    def __init__(self, placeholder: str = "搜索", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(False)
        self.setFixedHeight(36)
        self.setStyleSheet(f"padding-left: 30px; background-image: none;")


class Toast(QFrame):
    """Small transient notification anchored near the bottom of the window."""

    def __init__(self, parent: QWidget, message: str, kind: str = "success") -> None:
        super().__init__(parent)
        self.setObjectName("toast")
        self._parent = parent
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 16, 10)
        layout.setSpacing(8)
        icon_name = {"success": "circle-check", "error": "circle-alert", "info": "info", "warning": "triangle-alert"}.get(kind, "info")
        layout.addWidget(IconLabel(icon_name, "onAccent", 16))
        label = make_label(message, "toastLabel")
        label.setWordWrap(True)
        label.setMaximumWidth(460)
        layout.addWidget(label)
        self.setMaximumWidth(560)
        self.adjustSize()
        self.show()
        self.raise_()

    def reposition(self) -> None:
        parent = self._parent
        if parent is None:
            return
        self.adjustSize()
        x = max(16, (parent.width() - self.width()) // 2)
        y = parent.height() - self.height() - 34
        self.move(x, y)


class Dot(QWidget):
    """Tiny status dot."""

    def __init__(self, color_key: str = "text_tertiary", size: int = 8, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color_key = color_key
        self._size = size
        self.setFixedSize(size + 4, size + 4)
        theme.changed.connect(self.update)

    def set_color(self, color_key: str) -> None:
        self._color_key = color_key
        self.update()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        color = QColor(theme.tone(self._color_key))
        painter.setBrush(color)
        offset = (self.width() - self._size) / 2
        painter.drawEllipse(int(offset), int(offset), self._size, self._size)
        painter.end()
