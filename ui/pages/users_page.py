# -*- coding: utf-8 -*-
"""Listen list management: WeChat friends / groups bound to a prompt."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app import prompts
from app.config_store import ConfigError, load_config, save_listen_list

try:  # Added for the private/group chat split (4.0.1); keep graceful if absent.
    from app.config_store import get_chat_type_overrides, save_chat_type_overrides
except ImportError:  # pragma: no cover - older config_store
    get_chat_type_overrides = None  # type: ignore[assignment]
    save_chat_type_overrides = None  # type: ignore[assignment]

from ui.dialogs import confirm
from ui.icons import IconLabel
from ui.theme import theme
from ui.widgets import (
    AppButton,
    Avatar,
    EmptyState,
    IconButton,
    ScrollPage,
    clear_layout,
    make_label,
    repolish,
)

_RUNNING_STATES = ("running", "starting", "stopping")

# (stored override value, selector label, compact badge label)
_CHAT_TYPE_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("auto", "自动识别", "自动识别"),
    ("friend", "私聊", "私聊"),
    ("group", "群聊", "群聊"),
)
_VALID_CHAT_TYPES = ("auto", "friend", "group")
_TYPE_HINT = "自动识别异常时可手动指定；修改后重启 Bot 生效"


def _normalize_overrides(value: Any) -> dict[str, str]:
    """Accept only explicit friend/group overrides; ignore unknown values."""
    result: dict[str, str] = {}
    if not isinstance(value, dict):
        return result
    for name, kind in value.items():
        clean_name = str(name).strip()
        if not clean_name:
            continue
        clean_kind = str(kind).strip().lower()
        if clean_kind in ("group", "群聊", "群"):
            result[clean_name] = "group"
        elif clean_kind in ("friend", "private", "私聊"):
            result[clean_name] = "friend"
    return result


def _prepare_empty_state(empty_state: EmptyState, width: int = 340) -> EmptyState:
    """Give the wrapped description an explicit width/height.

    EmptyState's description label is word-wrapped inside a centre-aligned layout;
    without an explicit size Qt may assign it less height than the wrapped text
    needs and clip its last line.
    """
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


class ListenRow(QFrame):
    """One editable listen-list entry: avatar, nickname, prompt, actions."""

    changed = Signal()
    remove_requested = Signal()
    open_requested = Signal()

    def __init__(
        self,
        name: str,
        prompt: str,
        prompt_names: list[str],
        prompt_meta: dict[str, dict[str, Any]],
        *,
        chat_type: str = "auto",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("sectionCard")
        self._prompt_names = list(prompt_names)
        self._prompt_meta = dict(prompt_meta)
        chat_type = chat_type if chat_type in _VALID_CHAT_TYPES else "auto"
        self._building = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(7)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        self.avatar = Avatar(name or "?", 36)
        top.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignVCenter)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("微信昵称或群聊名称（需与微信中完全一致）")
        self.name_edit.setMaxLength(50)
        self.name_edit.setMinimumWidth(150)
        self.name_edit.setText(name or "")
        self.name_edit.setToolTip("填写电脑微信里显示的昵称或群聊名称，Bot 只会回复这些会话")
        top.addWidget(self.name_edit, 1)
        self.prompt_combo = QComboBox()
        self.prompt_combo.setMinimumWidth(136)
        self.prompt_combo.setMaximumWidth(170)
        self.prompt_combo.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.prompt_combo.setToolTip("选择这个会话使用的角色提示词")
        top.addWidget(self.prompt_combo, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(make_label("类型", "fieldHint"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.type_combo = QComboBox()
        for value, label, _badge in _CHAT_TYPE_OPTIONS:
            self.type_combo.addItem(label, value)
        self.type_combo.setMinimumWidth(112)
        self.type_combo.setMaximumWidth(118)
        self.type_combo.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.type_combo.setToolTip(
            "聊天类型：默认自动识别（Bot 根据消息元数据判断私聊/群聊）；自动识别异常时可手动指定；修改后重启 Bot 生效。"
        )
        type_index = self.type_combo.findData(chat_type)
        self.type_combo.setCurrentIndex(type_index if type_index >= 0 else 0)
        top.addWidget(self.type_combo, 0, Qt.AlignmentFlag.AlignVCenter)
        self.open_btn = IconButton("message-square", "查看该会话的微信聊天记录", tone="secondary", size=16, icon_size=16)
        top.addWidget(self.open_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.remove_btn = IconButton("trash-2", "移除此监听对象", tone="danger", size=16, icon_size=16)
        top.addWidget(self.remove_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(46, 0, 0, 0)
        bottom.setSpacing(7)
        self.badge = make_label("", "badgeMuted")
        bottom.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hint = make_label("", "hint", wrap=True)
        bottom.addWidget(self.hint, 1)
        self.type_badge = make_label("", "pill")
        bottom.addWidget(self.type_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(bottom)

        self._set_choices(prompt)
        self._update_hint()
        self._update_type_badge()
        self._building = False

        self.name_edit.textChanged.connect(self._on_name_changed)
        self.prompt_combo.currentIndexChanged.connect(self._on_prompt_changed)
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)
        self.remove_btn.clicked.connect(self.remove_requested.emit)
        self.open_btn.clicked.connect(self.open_requested.emit)

    # ------------------------------------------------------------------ state
    @property
    def name(self) -> str:
        return self.name_edit.text().strip()

    @property
    def prompt(self) -> str:
        return str(self.prompt_combo.currentData() or "")

    @property
    def chat_type(self) -> str:
        """Explicit override: 'auto' (no override), 'friend' or 'group'."""
        value = str(self.type_combo.currentData() or "auto")
        return value if value in _VALID_CHAT_TYPES else "auto"

    def set_chat_type(self, value: str) -> None:
        value = value if value in _VALID_CHAT_TYPES else "auto"
        self.type_combo.blockSignals(True)
        index = self.type_combo.findData(value)
        self.type_combo.setCurrentIndex(index if index >= 0 else 0)
        self.type_combo.blockSignals(False)
        self._update_type_badge()

    def _update_type_badge(self) -> None:
        kind = self.chat_type
        if kind == "group":
            text, object_name, tooltip = "群聊", "pillDark", f"已手动指定为群聊；{_TYPE_HINT}。"
        elif kind == "friend":
            text, object_name, tooltip = "私聊", "pillDark", f"已手动指定为私聊；{_TYPE_HINT}。"
        else:
            text = "自动识别"
            object_name = "pill"
            tooltip = f"Bot 根据消息元数据自动判断私聊或群聊；{_TYPE_HINT}。"
        if self.type_badge.text() != text:
            self.type_badge.setText(text)
        if self.type_badge.toolTip() != tooltip:
            self.type_badge.setToolTip(tooltip)
        if self.type_badge.objectName() != object_name:
            self.type_badge.setObjectName(object_name)
            repolish(self.type_badge)

    def _set_choices(self, current: str) -> None:
        current = str(current or "")
        self.prompt_combo.blockSignals(True)
        self.prompt_combo.clear()
        for name in self._prompt_names:
            self.prompt_combo.addItem(name, name)
        if current and current not in self._prompt_names:
            self.prompt_combo.addItem(f"{current}（文件缺失）", current)
        if not self._prompt_names and not current:
            self.prompt_combo.addItem("暂无提示词", "")
        index = self.prompt_combo.findData(current) if current else -1
        if index >= 0:
            self.prompt_combo.setCurrentIndex(index)
        elif self._prompt_names:
            self.prompt_combo.setCurrentIndex(0)
        self.prompt_combo.blockSignals(False)

    def set_prompt_context(self, prompt_names: list[str], prompt_meta: dict[str, dict[str, Any]]) -> None:
        """Refresh dropdown choices after prompt files changed, keeping the selection."""
        current = self.prompt
        self._prompt_names = list(prompt_names)
        self._prompt_meta = dict(prompt_meta)
        self._set_choices(current)
        self._update_hint()

    def _set_badge(self, text: str, object_name: str) -> None:
        if self.badge.text() != text:
            self.badge.setText(text)
        if self.badge.objectName() != object_name:
            self.badge.setObjectName(object_name)
            repolish(self.badge)

    def _set_hint(self, text: str, object_name: str) -> None:
        if self.hint.text() != text:
            self.hint.setText(text)
        if self.hint.objectName() != object_name:
            self.hint.setObjectName(object_name)
            repolish(self.hint)

    def _update_hint(self) -> None:
        prompt = self.prompt
        meta = self._prompt_meta.get(prompt) if prompt else None
        if prompt and meta is not None:
            self._set_badge("已绑定", "badgeMuted")
            chars = int(meta.get("char_count", 0) or 0)
            self._set_hint(f"已关联角色人设「{prompt}」· {chars:,} 字符", "hint")
        elif prompt:
            self._set_badge("文件缺失", "badgeDanger")
            self._set_hint(f"提示词文件「{prompt}」不存在，请重新选择，或到「提示词」中创建。", "errorText")
        else:
            self._set_badge("待绑定", "badgeWarning")
            if not self._prompt_names:
                self._set_hint("还没有角色提示词。请先到「提示词」创建角色，再回来为这个会话选择提示词。", "hint")
            else:
                self._set_hint("还没有选择角色提示词，保存前请为这个会话选择一个提示词。", "hint")

    # ------------------------------------------------------------------ slots
    def _on_name_changed(self, text: str) -> None:
        self.avatar.set_name(text.strip() or "?")
        self.clear_invalid()
        if not self._building:
            self.changed.emit()

    def _on_prompt_changed(self, _index: int) -> None:
        self.clear_invalid()
        self._update_hint()
        if not self._building:
            self.changed.emit()

    def _on_type_changed(self, _index: int) -> None:
        self._update_type_badge()
        if not self._building:
            self.changed.emit()

    # ------------------------------------------------------------------ validation
    def set_invalid(self, field: str | None) -> None:
        self.name_edit.setProperty("invalid", field == "name")
        repolish(self.name_edit)
        if field == "prompt":
            self.prompt_combo.setStyleSheet(f"QComboBox {{ border: 1px solid {theme.c('danger')}; }}")
        else:
            self.prompt_combo.setStyleSheet("")
        target = self.name_edit if field == "name" else self.prompt_combo if field == "prompt" else None
        if target is not None:
            target.setFocus()

    def clear_invalid(self) -> None:
        if self.name_edit.property("invalid"):
            self.name_edit.setProperty("invalid", False)
            repolish(self.name_edit)
        if self.prompt_combo.styleSheet():
            self.prompt_combo.setStyleSheet("")


class UsersPage(ScrollPage):
    def __init__(self, window: Any) -> None:
        super().__init__(
            "监听与用户",
            "管理自动回复的微信好友与群聊，并为每个会话绑定角色提示词",
            max_content_width=1040,
        )
        self.window_ref = window
        self._rows: list[ListenRow] = []
        self._dirty = False
        self._restart_pending = False
        self._loading = False
        self._prompt_names: list[str] = []
        self._prompt_meta: dict[str, dict[str, Any]] = {}
        # Chat-type overrides as last loaded from config, and the nicknames managed
        # by those rows.  Overrides for chats outside the listen list are preserved.
        self._overrides: dict[str, str] = {}
        self._original_names: list[str] = []
        self._build()
        self.finalize_layout()
        self.refresh()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        # Header actions
        self.dirty_badge = make_label("有未保存的修改", "badgeWarning")
        self.dirty_badge.setVisible(False)
        self.header.add_action(self.dirty_badge)
        self.reset_btn = IconButton("rotate-ccw", "撤销未保存的修改", tone="secondary", size=16, icon_size=16)
        self.reset_btn.setEnabled(False)
        self.reset_btn.clicked.connect(self._discard)
        self.header.add_action(self.reset_btn)
        self.save_btn = AppButton("保存更改", "primary", icon_name="check", icon_tone="onAccent", height=34)
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._save)
        self.header.add_action(self.save_btn)

        # Info / restart banner
        self.banner = QFrame()
        self.banner.setObjectName("cardFlat")
        banner_layout = QHBoxLayout(self.banner)
        banner_layout.setContentsMargins(14, 10, 10, 10)
        banner_layout.setSpacing(9)
        self.banner_icon = IconLabel("info", "secondary", 16)
        banner_layout.addWidget(self.banner_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.banner_label = make_label("", "hint", wrap=True)
        banner_layout.addWidget(self.banner_label, 1)
        self.restart_btn = AppButton("重启 Bot", "secondary", icon_name="refresh-cw", height=32)
        self.restart_btn.setVisible(False)
        self.restart_btn.clicked.connect(self._restart_bot)
        banner_layout.addWidget(self.restart_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.group_btn = AppButton("群聊规则", "ghost", icon_name="settings", icon_tone="secondary", icon_size=14, height=30)
        self.group_btn.setToolTip("群聊 @ 回复、关键词与回复概率等设置位于「设置 → 消息与群聊」")
        self.group_btn.clicked.connect(lambda: self._open_settings("message"))
        banner_layout.addWidget(self.group_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.add(self.banner)

        # Listen list card
        self.card = QFrame()
        self.card.setObjectName("card")
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(18, 16, 18, 16)
        card_layout.setSpacing(12)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        head.addWidget(IconLabel("users", "secondary", 18))
        head.addWidget(make_label("监听列表", "cardTitle"))
        self.count_label = make_label("0 个会话", "pill")
        head.addWidget(self.count_label)
        head.addStretch(1)
        self.add_btn = AppButton("添加监听对象", "secondary", icon_name="plus", height=34)
        self.add_btn.clicked.connect(self._add_row)
        head.addWidget(self.add_btn)
        card_layout.addLayout(head)

        hint_row = QHBoxLayout()
        hint_row.setContentsMargins(0, 0, 0, 0)
        hint_row.setSpacing(6)
        hint_row.addWidget(IconLabel("info", "tertiary", 13), 0, Qt.AlignmentFlag.AlignTop)
        self.type_hint = make_label(
            "聊天类型默认自动识别；自动识别异常时可手动指定；修改后重启 Bot 生效。",
            "hint",
            wrap=True,
        )
        hint_row.addWidget(self.type_hint, 1)
        card_layout.addLayout(hint_row)

        self.error_label = make_label("", "errorText", wrap=True)
        self.error_label.setVisible(False)
        card_layout.addWidget(self.error_label)

        self.rows_host = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(8)
        card_layout.addWidget(self.rows_host)

        self.empty_host = QWidget()
        self.empty_layout = QVBoxLayout(self.empty_host)
        self.empty_layout.setContentsMargins(0, 0, 0, 0)
        self.empty_layout.setSpacing(2)
        self.empty_host.setVisible(False)
        card_layout.addWidget(self.empty_host)

        self.add(self.card)
        self.add_stretch()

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

    def _read_overrides(self) -> dict[str, str]:
        """Read the chat-type override map, tolerating older config_store modules."""
        fn = get_chat_type_overrides
        if callable(fn):
            try:
                return _normalize_overrides(fn())
            except Exception:
                pass
        try:
            return _normalize_overrides(load_config().get("CHAT_TYPE_OVERRIDES", {}))
        except Exception:
            return {}

    def _write_overrides(self, overrides: dict[str, str]) -> None:
        fn = save_chat_type_overrides
        if not callable(fn):
            raise ConfigError("当前版本不支持聊天类型设置，请更新应用后再试。")
        fn(overrides)

    def _build_overrides(self, rows: list[ListenRow]) -> dict[str, str]:
        """Build the override map to persist from the current rows.

        - rows set to 自动识别 are removed from the map;
        - rows set to 私聊/群聊 are written under their current nickname (so a
          rename migrates the override and a removal drops it);
        - overrides for chats that are not managed by any row (e.g. a group chat
          receiving contexts without being in LISTEN_LIST) are preserved.
        """
        original = set(self._original_names)
        row_names = {row.name for row in rows if row.name}
        result: dict[str, str] = {
            name: kind
            for name, kind in self._overrides.items()
            if name not in original and name not in row_names and kind in ("friend", "group")
        }
        for row in rows:
            name = row.name
            kind = row.chat_type
            if name and kind in ("friend", "group"):
                result[name] = kind
        return result

    def _open_settings(self, section: str) -> None:
        self._call("show_page", "settings", section=section)

    def _scroll_to_bottom(self) -> None:
        bar = self.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    # ------------------------------------------------------------------ layout width
    def _sync_content_width(self) -> None:
        """ScrollPage's centering row gives the content only part of the width.

        Pin it to the visible viewport (up to the configured max width) so the
        cards and rows use the full page instead of collapsing to sizeHint.
        """
        try:
            avail = self.scroll.viewport().width()
            if avail <= 0:
                avail = self.width() - 54
            target = max(320, min(self._max_content_width, avail - 12))
            if self.content.width() != target or self.content.maximumWidth() != target:
                self.content.setFixedWidth(target)
        except Exception:
            pass

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_content_width()

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self._sync_content_width)

    # ------------------------------------------------------------------ refresh
    def refresh(self) -> None:
        self._sync_content_width()
        try:
            rows = prompts.list_prompts()
            self._prompt_meta = {str(row["name"]): row for row in rows}
            self._prompt_names = sorted(self._prompt_meta.keys(), key=lambda item: item.lower())
        except Exception:
            self._prompt_meta = {}
            self._prompt_names = []

        try:
            listen = load_config().get("LISTEN_LIST", [])
        except Exception as exc:
            listen = []
            self._show_error(f"读取配置失败：{exc}")

        state = self._bot_state()
        if state not in ("running", "starting"):
            self._restart_pending = False

        if not self._dirty:
            self._overrides = self._read_overrides()
            self._set_rows_from(listen)
        else:
            for row in self._rows:
                row.set_prompt_context(self._prompt_names, self._prompt_meta)
            self._sync_rows_ui()

    def on_shown(self) -> None:
        self.refresh()

    def _set_rows_from(self, listen: list[Any]) -> None:
        self._loading = True
        for row in self._rows:
            self.rows_layout.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        self._rows = []
        self._original_names = []
        for item in listen:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            name = str(item[0]).strip()
            prompt = str(item[1]).strip()
            if not name:
                continue
            if name not in self._original_names:
                self._original_names.append(name)
            self._append_row(name, prompt, chat_type=self._overrides.get(name, "auto"))
        self._loading = False
        self._sync_rows_ui()

    def _append_row(self, name: str = "", prompt: str = "", chat_type: str = "auto") -> ListenRow:
        row = ListenRow(name, prompt, self._prompt_names, self._prompt_meta, chat_type=chat_type)
        row.changed.connect(self._on_row_changed)
        row.remove_requested.connect(lambda r=row: self._remove_row(r))
        row.open_requested.connect(lambda r=row: self._open_row(r))
        self._rows.append(row)
        self.rows_layout.addWidget(row)
        return row

    def _sync_rows_ui(self) -> None:
        count = len(self._rows)
        self.count_label.setText(f"{count} 个会话")
        self.rows_host.setVisible(count > 0)
        self.empty_host.setVisible(count == 0)
        if count == 0:
            self._rebuild_empty()
        self._update_ui_state()

    def _add_empty_state(self, empty_state: EmptyState) -> None:
        """Host an EmptyState with center alignment so its wrapped description keeps
        its full height (word-wrapped QLabels in a stretch-centered layout can be
        squeezed and clip their last line)."""
        _prepare_empty_state(empty_state)
        host = QWidget()
        host_layout = QVBoxLayout(host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(0)
        host_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        host_layout.addWidget(empty_state)
        self.empty_layout.addWidget(host)

    def _rebuild_empty(self) -> None:
        clear_layout(self.empty_layout)
        if not self._prompt_names:
            action = AppButton("去创建提示词", "primary", icon_name="sparkles", icon_tone="onAccent", height=36)
            action.clicked.connect(lambda: self._call("show_page", "prompts"))
            self._add_empty_state(
                EmptyState(
                    "users",
                    "还没有角色提示词",
                    "监听会话需要绑定一个角色提示词。先到「提示词」创建角色人设，再回来添加要自动回复的会话。",
                    action=action,
                )
            )
            return
        action = AppButton("添加监听对象", "primary", icon_name="plus", icon_tone="onAccent", height=36)
        action.clicked.connect(self._add_row)
        self._add_empty_state(
            EmptyState(
                "users",
                "还没有监听任何会话",
                "添加要自动回复的微信好友或群聊，并为它选择一个角色提示词。",
                action=action,
            )
        )
        link_row = QHBoxLayout()
        link_row.setContentsMargins(0, 0, 0, 4)
        link_row.addStretch(1)
        link = AppButton("管理提示词角色", "link", icon_name="arrow-up-right", icon_tone="secondary", height=28)
        link.clicked.connect(lambda: self._call("show_page", "prompts"))
        link_row.addWidget(link)
        link_row.addStretch(1)
        self.empty_layout.addLayout(link_row)

    def _update_ui_state(self) -> None:
        state = self._bot_state()
        running = state in ("running", "starting")
        if not running:
            self._restart_pending = False
        self.save_btn.setEnabled(self._dirty)
        self.reset_btn.setEnabled(self._dirty)
        self.dirty_badge.setVisible(self._dirty)
        if self._restart_pending and running:
            self._set_banner(
                "warningCard",
                "triangle-alert",
                "warning",
                "监听列表已保存，但 Bot 仍在运行。重启 Bot 后新的监听设置才会生效。",
            )
            self.restart_btn.setVisible(True)
        elif self._dirty:
            self._set_banner(
                "cardFlat",
                "info",
                "secondary",
                "有未保存的修改。保存后需要重启 Bot 才会生效。",
            )
            self.restart_btn.setVisible(False)
        else:
            if running:
                text = "监听列表决定 Bot 自动回复哪些会话。Bot 当前正在运行，保存修改后需要重启 Bot 才会生效。"
            else:
                text = "监听列表决定 Bot 自动回复哪些会话。修改并保存后，需要重启 Bot 才会生效。"
            self._set_banner("cardFlat", "info", "secondary", text)
            self.restart_btn.setVisible(False)

    def _set_banner(self, object_name: str, icon_name: str, icon_tone: str, text: str) -> None:
        if self.banner.objectName() != object_name:
            self.banner.setObjectName(object_name)
            repolish(self.banner)
        self.banner_icon.set_icon(icon_name, icon_tone)
        if self.banner_label.text() != text:
            self.banner_label.setText(text)

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def _clear_error(self) -> None:
        if self.error_label.isVisible() or self.error_label.text():
            self.error_label.setText("")
            self.error_label.setVisible(False)

    def _set_dirty(self, value: bool) -> None:
        if value:
            self._restart_pending = False
        if self._dirty == value:
            self._update_ui_state()
            return
        self._dirty = value
        self._update_ui_state()

    # ------------------------------------------------------------------ row actions
    def _on_row_changed(self) -> None:
        if self._loading:
            return
        self._clear_error()
        self._set_dirty(True)

    def _add_row(self) -> None:
        default_prompt = self._prompt_names[0] if self._prompt_names else ""
        row = self._append_row("", default_prompt, chat_type="auto")
        self._clear_error()
        self._sync_rows_ui()
        self._set_dirty(True)
        row.clear_invalid()
        row.name_edit.setFocus()
        QTimer.singleShot(0, self._scroll_to_bottom)

    def _remove_row(self, row: ListenRow) -> None:
        if row not in self._rows:
            return
        self._rows.remove(row)
        self.rows_layout.removeWidget(row)
        row.setParent(None)
        row.deleteLater()
        self._clear_error()
        self._sync_rows_ui()
        self._set_dirty(True)

    def _open_row(self, row: ListenRow) -> None:
        name = row.name
        if not name:
            self._toast("请先填写微信昵称，再查看该会话的聊天记录。", "warning")
            row.name_edit.setFocus()
            return
        self._call("open_wechat_user", name)

    # ------------------------------------------------------------------ save / discard
    def _save(self) -> None:
        self._clear_error()
        for row in self._rows:
            row.set_invalid(None)
        seen: dict[str, int] = {}
        first_bad: tuple[ListenRow, str, str] | None = None
        for index, row in enumerate(self._rows, start=1):
            name = row.name
            prompt = row.prompt
            if not name:
                first_bad = (row, "name", f"第 {index} 行的微信昵称不能为空。")
                break
            if name in seen:
                first_bad = (row, "name", f"微信昵称「{name}」重复了，同一个会话只能监听一次。")
                break
            seen[name] = index
            if not prompt:
                if not self._prompt_names:
                    first_bad = (row, "prompt", f"「{name}」还没有可用的角色提示词，请先到「提示词」创建角色。")
                else:
                    first_bad = (row, "prompt", f"「{name}」还没有选择角色提示词。")
                break
            if prompt not in self._prompt_meta:
                first_bad = (row, "prompt", f"「{name}」绑定的提示词文件「{prompt}」不存在，请重新选择或到「提示词」中创建。")
                break
        if first_bad is not None:
            row, field, message = first_bad
            row.set_invalid(field)
            self._show_error(message)
            self._toast(message, "error")
            return

        data = [[row.name, row.prompt] for row in self._rows]
        overrides = self._build_overrides(self._rows)
        try:
            save_listen_list(data)
        except ConfigError as exc:
            self._show_error(str(exc))
            self._toast(str(exc), "error")
            return
        except Exception as exc:
            message = f"保存监听列表失败：{exc}"
            self._show_error(message)
            self._toast(message, "error")
            return

        try:
            self._write_overrides(overrides)
        except Exception as exc:
            # LISTEN_LIST is already persisted; reload so the UI matches disk and
            # report the partial failure clearly instead of leaving a dirty draft.
            state = self._bot_state()
            self._restart_pending = state in ("running", "starting")
            self._dirty = False
            message = f"监听列表已保存，但聊天类型设置保存失败：{exc}"
            self.refresh()
            self._show_error(message)
            self._toast(message, "error")
            self._call("refresh_prompts")
            self._call("on_data_changed")
            return

        state = self._bot_state()
        self._restart_pending = state in ("running", "starting")
        self._dirty = False
        self.refresh()
        self._call("refresh_prompts")
        self._call("on_data_changed")
        if self._restart_pending:
            self._toast("监听列表已保存，重启 Bot 后生效。", "success")
        else:
            self._toast("监听列表已保存。", "success")

    def _discard(self) -> None:
        if not self._dirty:
            return
        if not confirm(
            self.window_ref,
            "放弃未保存的修改",
            "确定放弃这些监听列表修改，恢复为已保存的内容吗？",
            confirm_text="放弃修改",
            cancel_text="继续编辑",
            danger=True,
        ):
            return
        self._dirty = False
        self._restart_pending = False
        self._clear_error()
        self.refresh()
        self._toast("已恢复为已保存的监听列表。", "info")

    def _restart_bot(self) -> None:
        restart = getattr(self.window_ref, "restart_bot", None)
        try:
            if callable(restart):
                restart()
            else:
                stop = getattr(self.window_ref, "stop_bot", None)
                start = getattr(self.window_ref, "start_bot", None)
                if callable(stop):
                    stop()
                if callable(start):
                    QTimer.singleShot(1200, start)
        except Exception as exc:
            self._toast(f"重启 Bot 失败：{exc}", "error")
            return
        self._restart_pending = False
        self._update_ui_state()
        self._toast("正在重启 Bot，新的监听列表将在启动后生效…", "info")
