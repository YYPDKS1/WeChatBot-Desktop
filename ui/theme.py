# -*- coding: utf-8 -*-
"""Monochrome design tokens and Qt stylesheet for the desktop app."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from app import paths

LIGHT: dict[str, str] = {
    "name": "light",
    "bg": "#FFFFFF",
    "bg_sidebar": "#F7F7F8",
    "bg_elevated": "#FFFFFF",
    "bg_subtle": "#F6F6F7",
    "bg_hover": "#EEEEEF",
    "bg_active": "#E7E7E9",
    "bg_input": "#FFFFFF",
    "bg_chip": "#F2F2F3",
    "border": "#E7E7E8",
    "border_strong": "#D5D5D8",
    "border_subtle": "#EFEFF0",
    "text": "#0D0D0D",
    "text_secondary": "#5F5F63",
    "text_tertiary": "#8C8C91",
    "text_inverse": "#FFFFFF",
    "accent": "#0D0D0D",
    "accent_hover": "#2B2B2D",
    "accent_text": "#FFFFFF",
    "card": "#FFFFFF",
    "card_alt": "#FAFAFA",
    "chat_user_bg": "#0D0D0D",
    "chat_user_text": "#FFFFFF",
    "chat_assistant_bg": "#F7F7F8",
    "success": "#1C7C45",
    "success_bg": "#EFF7F2",
    "warning": "#9A6700",
    "warning_bg": "#FFF8E8",
    "danger": "#B42318",
    "danger_bg": "#FDECEA",
    "log_bg": "#111112",
    "log_border": "#242426",
    "log_text": "#E7E7E9",
    "log_muted": "#8A8A8F",
    "shadow": "rgba(0, 0, 0, 28)",
    "scroll": "#CFCFD3",
    "scroll_hover": "#A9A9AF",
    "selection": "#D9D9DC",
    "success_dot": "#22A05A",
}

DARK: dict[str, str] = {
    "name": "dark",
    "bg": "#0F0F10",
    "bg_sidebar": "#171718",
    "bg_elevated": "#19191A",
    "bg_subtle": "#1D1D1F",
    "bg_hover": "#252527",
    "bg_active": "#2B2B2E",
    "bg_input": "#171718",
    "bg_chip": "#232325",
    "border": "#2A2A2D",
    "border_strong": "#3B3B3F",
    "border_subtle": "#232326",
    "text": "#F2F2F3",
    "text_secondary": "#B5B5BA",
    "text_tertiary": "#85858C",
    "text_inverse": "#0D0D0D",
    "accent": "#FFFFFF",
    "accent_hover": "#E4E4E6",
    "accent_text": "#0D0D0D",
    "card": "#151516",
    "card_alt": "#1A1A1C",
    "chat_user_bg": "#FFFFFF",
    "chat_user_text": "#0D0D0D",
    "chat_assistant_bg": "#1E1E20",
    "success": "#5FD08A",
    "success_bg": "#14261B",
    "warning": "#E5B45E",
    "warning_bg": "#2A2113",
    "danger": "#FF7B72",
    "danger_bg": "#2B1614",
    "log_bg": "#09090A",
    "log_border": "#222224",
    "log_text": "#E7E7E9",
    "log_muted": "#85858A",
    "shadow": "rgba(0, 0, 0, 140)",
    "scroll": "#3A3A3E",
    "scroll_hover": "#55555B",
    "selection": "#4A4A50",
    "success_dot": "#5FD08A",
}

TONES = {
    "primary": "text",
    "secondary": "text_secondary",
    "tertiary": "text_tertiary",
    "muted": "text_tertiary",
    "inverse": "text_inverse",
    "accent": "accent",
    "onAccent": "accent_text",
    "danger": "danger",
    "success": "success",
    "warning": "warning",
}


def _asset_url(name: str) -> str:
    file = paths.resource_dir() / "assets" / "icons" / name
    return file.as_posix()


class ThemeManager(QObject):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._name = "light"

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_dark(self) -> bool:
        return self._name == "dark"

    def tokens(self) -> dict[str, str]:
        return DARK if self._name == "dark" else LIGHT

    def c(self, key: str) -> str:
        return self.tokens().get(key, "#000000")

    def tone(self, tone: str) -> str:
        return self.c(TONES.get(tone, tone))

    def set(self, name: str, *, emit: bool = True) -> None:
        name = "dark" if str(name).lower() == "dark" else "light"
        if name == self._name:
            return
        self._name = name
        if emit:
            self.changed.emit()

    def toggle(self) -> str:
        self.set("light" if self.is_dark else "dark")
        return self._name

    def stylesheet(self) -> str:
        c = self.tokens()
        arrow = _asset_url("chevron-down-light.svg" if self.is_dark else "chevron-down-dark.svg")
        return _QSS.format(
            bg=c["bg"],
            bg_sidebar=c["bg_sidebar"],
            bg_elevated=c["bg_elevated"],
            bg_subtle=c["bg_subtle"],
            bg_hover=c["bg_hover"],
            bg_active=c["bg_active"],
            bg_input=c["bg_input"],
            bg_chip=c["bg_chip"],
            border=c["border"],
            border_strong=c["border_strong"],
            border_subtle=c["border_subtle"],
            text=c["text"],
            text_secondary=c["text_secondary"],
            text_tertiary=c["text_tertiary"],
            text_inverse=c["text_inverse"],
            accent=c["accent"],
            accent_hover=c["accent_hover"],
            accent_text=c["accent_text"],
            card=c["card"],
            card_alt=c["card_alt"],
            chat_user_bg=c["chat_user_bg"],
            chat_user_text=c["chat_user_text"],
            chat_assistant_bg=c["chat_assistant_bg"],
            success=c["success"],
            success_bg=c["success_bg"],
            warning=c["warning"],
            warning_bg=c["warning_bg"],
            danger=c["danger"],
            danger_bg=c["danger_bg"],
            log_bg=c["log_bg"],
            log_border=c["log_border"],
            log_text=c["log_text"],
            log_muted=c["log_muted"],
            scroll=c["scroll"],
            scroll_hover=c["scroll_hover"],
            selection=c["selection"],
            arrow=arrow,
        )


theme = ThemeManager()


_QSS = r"""
* {{
    font-size: 14px;
}}
QMainWindow, QWidget#appRoot {{
    background: {bg};
    color: {text};
}}
QWidget {{
    color: {text};
    selection-background-color: {selection};
    selection-color: {text};
}}
QToolTip {{
    background: {accent};
    color: {accent_text};
    border: none;
    padding: 6px 9px;
    border-radius: 6px;
    font-size: 12px;
}}
QLabel {{
    background: transparent;
    border: none;
}}
QLabel#pageTitle {{ font-size: 28px; font-weight: 700; color: {text}; }}
QLabel#pageSubtitle {{ font-size: 13px; color: {text_secondary}; }}
QLabel#sectionTitle {{ font-size: 16px; font-weight: 600; color: {text}; }}
QLabel#cardTitle {{ font-size: 15px; font-weight: 600; color: {text}; }}
QLabel#cardSubtitle {{ font-size: 12px; color: {text_secondary}; }}
QLabel#hint {{ font-size: 12px; color: {text_secondary}; }}
QLabel#muted {{ font-size: 13px; color: {text_tertiary}; }}
QLabel#fieldLabel {{ font-size: 13px; font-weight: 500; color: {text}; }}
QLabel#fieldHint {{ font-size: 12px; color: {text_tertiary}; }}
QLabel#metricValue {{ font-size: 28px; font-weight: 650; color: {text}; }}
QLabel#metricLabel {{ font-size: 12px; color: {text_secondary}; }}
QLabel#brandName {{ font-size: 16px; font-weight: 700; color: {text}; }}
QLabel#brandVersion {{ font-size: 10px; font-weight: 600; color: {text_tertiary}; }}
QLabel#emptyTitle {{ font-size: 25px; font-weight: 650; color: {text}; }}
QLabel#emptyDesc {{ font-size: 13px; color: {text_secondary}; }}
QLabel#sectionLabel {{ font-size: 11px; font-weight: 600; color: {text_tertiary}; }}
QLabel#dialogTitle {{ font-size: 18px; font-weight: 650; color: {text}; }}
QLabel#dialogBody {{ font-size: 13px; color: {text_secondary}; }}
QLabel#bubbleUserText {{ font-size: 15px; color: {chat_user_text}; }}
QLabel#bubbleAssistantText {{ font-size: 15px; color: {text}; }}
QLabel#bubbleMeta {{ font-size: 11px; color: {text_tertiary}; }}
QLabel#chatHeaderTitle {{ font-size: 15px; font-weight: 600; color: {text}; }}
QLabel#chatHeaderSub {{ font-size: 11px; color: {text_tertiary}; }}
QLabel#pill {{ font-size: 11px; color: {text_secondary}; background: {bg_chip}; border-radius: 8px; padding: 3px 8px; }}
QLabel#pillDark {{ font-size: 11px; color: {accent_text}; background: {accent}; border-radius: 8px; padding: 3px 8px; }}
QLabel#pillOutline {{ font-size: 11px; color: {text_secondary}; background: transparent; border: 1px solid {border}; border-radius: 8px; padding: 2px 8px; }}
QLabel#badgeSuccess {{ font-size: 11px; color: {success}; background: {success_bg}; border-radius: 8px; padding: 3px 8px; }}
QLabel#badgeWarning {{ font-size: 11px; color: {warning}; background: {warning_bg}; border-radius: 8px; padding: 3px 8px; }}
QLabel#badgeDanger {{ font-size: 11px; color: {danger}; background: {danger_bg}; border-radius: 8px; padding: 3px 8px; }}
QLabel#badgeMuted {{ font-size: 11px; color: {text_tertiary}; background: {bg_chip}; border-radius: 8px; padding: 3px 8px; }}
QLabel#errorText {{ font-size: 12px; color: {danger}; }}
QLabel#toastLabel {{ font-size: 13px; color: {accent_text}; }}
QLabel#logText {{ font-size: 12px; color: {log_text}; font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI"; }}
QLabel#timeText {{ font-size: 11px; color: {log_muted}; font-family: "Cascadia Mono", "Consolas"; }}
QLabel#logoSub {{ font-size: 12px; color: {text_tertiary}; }}

QPushButton {{
    border: none;
    outline: none;
}}
QPushButton[variant="primary"] {{
    background: {accent};
    color: {accent_text};
    border-radius: 10px;
    padding: 8px 16px;
    font-weight: 600;
    min-height: 20px;
}}
QPushButton[variant="primary"]:hover {{ background: {accent_hover}; }}
QPushButton[variant="primary"]:pressed {{ background: {accent_hover}; }}
QPushButton[variant="primary"]:disabled {{ background: {border_strong}; color: {text_tertiary}; }}
QPushButton[variant="secondary"] {{
    background: {card};
    color: {text};
    border: 1px solid {border_strong};
    border-radius: 10px;
    padding: 7px 14px;
    font-weight: 500;
}}
QPushButton[variant="secondary"]:hover {{ background: {bg_hover}; }}
QPushButton[variant="secondary"]:pressed {{ background: {bg_active}; }}
QPushButton[variant="secondary"]:disabled {{ color: {text_tertiary}; border-color: {border}; background: {bg_subtle}; }}
QPushButton[variant="ghost"] {{
    background: transparent;
    color: {text_secondary};
    border-radius: 9px;
    padding: 7px 10px;
    font-weight: 500;
}}
QPushButton[variant="ghost"]:hover {{ background: {bg_hover}; color: {text}; }}
QPushButton[variant="ghost"]:pressed {{ background: {bg_active}; }}
QPushButton[variant="ghost"]:disabled {{ color: {text_tertiary}; }}
QPushButton[variant="danger"] {{
    background: transparent;
    color: {danger};
    border: 1px solid transparent;
    border-radius: 9px;
    padding: 7px 10px;
    font-weight: 500;
}}
QPushButton[variant="danger"]:hover {{ background: {danger_bg}; }}
QPushButton[variant="danger"]:pressed {{ background: {danger_bg}; }}
QPushButton[variant="danger"]:disabled {{ color: {text_tertiary}; }}
QPushButton[variant="link"] {{
    background: transparent;
    color: {text};
    padding: 2px 0;
    font-weight: 500;
    text-align: left;
}}
QPushButton[variant="link"]:hover {{ color: {text_secondary}; }}
QPushButton[variant="chip"] {{
    background: {bg_subtle};
    color: {text};
    border: 1px solid {border};
    border-radius: 16px;
    padding: 7px 13px;
    text-align: left;
    font-size: 13px;
}}
QPushButton[variant="chip"]:hover {{ background: {bg_hover}; }}
QPushButton#iconButton {{
    background: transparent;
    border-radius: 9px;
    padding: 6px;
}}
QPushButton#iconButton:hover {{ background: {bg_hover}; }}
QPushButton#iconButton:pressed {{ background: {bg_active}; }}
QPushButton#iconButton:disabled {{ background: transparent; }}
QPushButton#navButton {{
    background: transparent;
    color: {text_secondary};
    text-align: left;
    border-radius: 10px;
    padding: 8px 11px;
    font-size: 14px;
    font-weight: 500;
}}
QPushButton#navButton:hover {{ background: {bg_hover}; color: {text}; }}
QPushButton#navButton:checked {{ background: {bg_active}; color: {text}; font-weight: 600; }}
QPushButton#newChatButton {{
    background: {accent};
    color: {accent_text};
    border-radius: 12px;
    padding: 10px 12px;
    font-weight: 600;
    text-align: left;
}}
QPushButton#newChatButton:hover {{ background: {accent_hover}; }}
QPushButton#sendButton {{
    background: {accent};
    border-radius: 18px;
    padding: 0;
}}
QPushButton#sendButton:hover {{ background: {accent_hover}; }}
QPushButton#sendButton:disabled {{ background: {border_strong}; }}
QPushButton#sendButton[variant="stop"] {{ background: {accent}; border-radius: 18px; }}
QPushButton#sendButton[variant="stop"]:hover {{ background: {accent_hover}; }}
QPushButton#toggleButton {{
    background: transparent;
    border-radius: 9px;
    padding: 7px;
}}
QPushButton#toggleButton:hover {{ background: {bg_hover}; }}
QPushButton#toggleButton:checked {{ background: {bg_active}; }}
QPushButton#listRowButton {{
    background: transparent;
    border-radius: 12px;
    text-align: left;
    padding: 10px 12px;
}}
QPushButton#listRowButton:hover {{ background: {bg_hover}; }}
QPushButton#listRowButton:checked {{ background: {bg_active}; }}

QLineEdit, QTextEdit, QPlainTextEdit {{
    background: {bg_input};
    color: {text};
    border: 1px solid {border_strong};
    border-radius: 10px;
    padding: 8px 11px;
    selection-background-color: {selection};
    selection-color: {text};
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {{ border: 1px solid {accent}; }}
QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled {{ background: {bg_subtle}; color: {text_tertiary}; }}
QLineEdit[invalid="true"] {{ border: 1px solid {danger}; }}
QTextEdit#codeEditor {{
    font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI";
    font-size: 13px;
    padding: 12px;
    border-radius: 12px;
}}
QTextEdit#composerEdit {{
    background: transparent;
    border: none;
    padding: 8px 6px 2px 6px;
    font-size: 15px;
    color: {text};
}}
QPlainTextEdit#logView {{
    background: {log_bg};
    color: {log_text};
    border: 1px solid {log_border};
    border-radius: 14px;
    padding: 14px;
    font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI";
    font-size: 12px;
    selection-background-color: #3A3A3F;
    selection-color: #FFFFFF;
}}
QComboBox {{
    background: {bg_input};
    color: {text};
    border: 1px solid {border_strong};
    border-radius: 10px;
    padding: 7px 11px;
    min-height: 22px;
}}
QComboBox:hover {{ border-color: {text_tertiary}; }}
QComboBox:focus {{ border: 1px solid {accent}; }}
QComboBox:disabled {{ background: {bg_subtle}; color: {text_tertiary}; }}
QComboBox::drop-down {{
    border: none;
    width: 28px;
    subcontrol-origin: padding;
    subcontrol-position: center right;
}}
QComboBox::down-arrow {{
    image: url("{arrow}");
    width: 14px;
    height: 14px;
}}
QComboBox QAbstractItemView {{
    background: {bg_elevated};
    color: {text};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 4px;
    outline: none;
    selection-background-color: {bg_active};
    selection-color: {text};
}}
QComboBox QAbstractItemView::item {{
    min-height: 30px;
    padding: 3px 8px;
    border-radius: 6px;
}}
QSpinBox, QDoubleSpinBox, QTimeEdit, QDateTimeEdit {{
    background: {bg_input};
    color: {text};
    border: 1px solid {border_strong};
    border-radius: 10px;
    padding: 7px 11px;
    min-height: 22px;
    selection-background-color: {selection};
    selection-color: {text};
}}
QSpinBox:focus, QDoubleSpinBox:focus, QTimeEdit:focus, QDateTimeEdit:focus {{ border: 1px solid {accent}; }}
QSpinBox:disabled, QDoubleSpinBox:disabled, QTimeEdit:disabled, QDateTimeEdit:disabled {{ background: {bg_subtle}; color: {text_tertiary}; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button,
QTimeEdit::up-button, QTimeEdit::down-button, QDateTimeEdit::up-button, QDateTimeEdit::down-button {{
    width: 0;
    height: 0;
    border: none;
}}

QCheckBox {{ spacing: 8px; color: {text}; }}
QCheckBox::indicator {{ width: 17px; height: 17px; border: 1px solid {border_strong}; border-radius: 5px; background: {bg_input}; }}
QCheckBox::indicator:checked {{ background: {accent}; border-color: {accent}; }}

QScrollArea {{ border: none; background: transparent; }}
QWidget#pageContentWrap, QWidget#pageContent, QWidget#sidebarScrollContent, QWidget#chatScrollContent {{
    background: transparent;
}}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px 2px 2px 0; }}
QScrollBar::handle:vertical {{ background: {scroll}; min-height: 30px; border-radius: 4px; margin: 0 2px; }}
QScrollBar::handle:vertical:hover {{ background: {scroll_hover}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; background: none; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0 2px 2px 2px; }}
QScrollBar::handle:horizontal {{ background: {scroll}; min-width: 30px; border-radius: 4px; margin: 2px 0; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; background: none; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: none; }}

QFrame#sidebar {{
    background: {bg_sidebar};
    border-right: 1px solid {border};
}}
QFrame#sidebarSeparator {{ background: {border}; max-height: 1px; min-height: 1px; border: none; }}
QFrame#card {{
    background: {card};
    border: 1px solid {border};
    border-radius: 16px;
}}
QFrame#cardFlat {{
    background: {card_alt};
    border: 1px solid {border_subtle};
    border-radius: 14px;
}}
QFrame#cardDark {{
    background: {accent};
    border: none;
    border-radius: 16px;
}}
QFrame#sidebarStatus {{
    background: {card};
    border: 1px solid {border};
    border-radius: 13px;
}}
QFrame#sidebarStatus:hover {{ background: {bg_hover}; }}
QFrame#chatItem {{
    background: transparent;
    border-radius: 10px;
}}
QFrame#chatItem:hover {{ background: {bg_hover}; }}
QFrame#chatItem[active="true"] {{ background: {bg_active}; }}
QFrame#chatItem QLabel {{ background: transparent; }}
QFrame#userBubble {{
    background: {chat_user_bg};
    border-radius: 18px;
    border: none;
}}
QFrame#assistantBubble {{
    background: {chat_assistant_bg};
    border-radius: 18px;
    border: 1px solid {border_subtle};
}}
QFrame#composer {{
    background: {card};
    border: 1px solid {border_strong};
    border-radius: 22px;
}}
QFrame#composer:focus-within {{ border: 1px solid {accent}; }}
QFrame#composerDisabled {{
    background: {card_alt};
    border: 1px solid {border};
    border-radius: 16px;
}}
QFrame#toast {{
    background: {accent};
    border-radius: 12px;
    border: 1px solid {accent};
}}
QFrame#toast QLabel {{ color: {accent_text}; }}
QFrame#dialog {{
    background: {bg_elevated};
    border: 1px solid {border};
    border-radius: 18px;
}}
QFrame#sectionCard {{
    background: {card_alt};
    border: 1px solid {border_subtle};
    border-radius: 14px;
}}
QFrame#divider {{ background: {border}; max-height: 1px; min-height: 1px; border: none; }}
QFrame#pillFrame {{
    background: {bg_chip};
    border-radius: 10px;
    border: none;
}}
QFrame#warningCard {{
    background: {warning_bg};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#dangerCard {{
    background: {danger_bg};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#successCard {{
    background: {success_bg};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#threadCard {{
    background: {card};
    border: 1px solid {border};
    border-radius: 16px;
}}
QMenu {{
    background: {bg_elevated};
    color: {text};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 5px;
}}
QMenu::item {{
    padding: 7px 22px 7px 12px;
    border-radius: 6px;
    min-width: 140px;
}}
QMenu::item:selected {{ background: {bg_hover}; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 4px 6px; }}
QDialog {{ background: {bg_elevated}; }}
QSplitter::handle {{ background: {border}; width: 1px; }}
QProgressBar {{ background: {bg_chip}; border: none; border-radius: 4px; height: 6px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {accent}; border-radius: 4px; }}
"""
