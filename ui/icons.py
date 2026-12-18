# -*- coding: utf-8 -*-
"""SVG icon helpers (Lucide icons, ISC licensed, embedded in assets/icons)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QLabel

from app import paths

_ICON_CACHE: dict[tuple[str, str, int, float], QPixmap] = {}
_SVG_TEXT_CACHE: dict[str, str] = {}

_ICON_DIR = paths.resource_dir() / "assets" / "icons"


def _raw_svg(name: str) -> str:
    if name in _SVG_TEXT_CACHE:
        return _SVG_TEXT_CACHE[name]
    file = _ICON_DIR / f"{name}.svg"
    if not file.exists():
        # A harmless fallback instead of crashing the whole UI.
        file = _ICON_DIR / "circle-dot.svg"
    text = file.read_text(encoding="utf-8")
    _SVG_TEXT_CACHE[name] = text
    return text


def _colored_svg(name: str, color: str, size: int) -> bytes:
    svg = _raw_svg(name)
    svg = svg.replace("currentColor", color)
    svg = re.sub(r'width="24"', f'width="{size}"', svg, count=1)
    svg = re.sub(r'height="24"', f'height="{size}"', svg, count=1)
    return svg.encode("utf-8")


def icon_pixmap(name: str, color: str, size: int = 18, dpr: float = 2.0) -> QPixmap:
    key = (name, color, size, dpr)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    renderer = QSvgRenderer(QByteArray(_colored_svg(name, color, size)))
    px = max(1, int(round(size * dpr)))
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(dpr)
    _ICON_CACHE[key] = pixmap
    return pixmap


def icon(name: str, color: str, size: int = 18) -> QIcon:
    qicon = QIcon()
    qicon.addPixmap(icon_pixmap(name, color, size, 1.0))
    qicon.addPixmap(icon_pixmap(name, color, size, 2.0))
    return qicon


def logo_pixmap(size: int, dpr: float = 2.0) -> QPixmap:
    """Render the bundled app mark (assets/logo.svg)."""
    key = ("__logo__", "logo", size, dpr)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    file = paths.resource_dir() / "assets" / "logo.svg"
    if not file.exists():
        return icon_pixmap("sparkles", "#0D0D0D", size, dpr)
    renderer = QSvgRenderer(str(file))
    px = max(1, int(round(size * dpr)))
    pixmap = QPixmap(px, px)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(dpr)
    _ICON_CACHE[key] = pixmap
    return pixmap


class IconLabel(QLabel):
    """A small theme-aware icon.

    ``tone`` is resolved through the active ThemeManager so icons automatically
    switch between light and dark palettes.
    """

    def __init__(
        self,
        name: str,
        tone: str = "secondary",
        size: int = 18,
        parent: Any = None,
        *,
        manager: Any = None,
    ) -> None:
        super().__init__(parent)
        self._name = name
        self._tone = tone
        self._size = size
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._refresh()
        target = manager
        if target is None:
            try:
                from ui.theme import theme as target  # local import to avoid cycles
            except Exception:
                target = None
        if target is not None:
            try:
                target.changed.connect(self._refresh)
            except Exception:
                pass

    def set_icon(self, name: str, tone: str | None = None) -> None:
        self._name = name
        if tone:
            self._tone = tone
        self._refresh()

    def set_tone(self, tone: str) -> None:
        self._tone = tone
        self._refresh()

    def _refresh(self) -> None:
        try:
            from ui.theme import theme as theme_obj

            color = theme_obj.tone(self._tone)
        except Exception:
            color = "#5D5D5D"
        self.setPixmap(icon_pixmap(self._name, color, self._size))


def apply_button_icon(button: Any, name: str, tone: str = "primary", size: int = 16) -> None:
    """Set a themed icon on a QPushButton (and remember it for refresh)."""
    button._icon_name = name  # type: ignore[attr-defined]
    button._icon_tone = tone  # type: ignore[attr-defined]
    button._icon_size = size  # type: ignore[attr-defined]
    try:
        from ui.theme import theme as theme_obj

        color = theme_obj.tone(tone)
    except Exception:
        color = "#0D0D0D"
    button.setIcon(icon(name, color, size))
    button.setIconSize(QSize(size, size))
