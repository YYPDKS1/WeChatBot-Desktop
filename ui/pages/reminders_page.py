# -*- coding: utf-8 -*-
"""Scheduled reminders: recurring and one-off reminders sent by the bot."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable

from PySide6.QtCore import QDateTime, QTime, Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QTextEdit,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from app import reminders
from app.config_store import load_config
from ui.dialogs import BaseDialog, confirm, error
from ui.icons import IconLabel
from ui.widgets import (
    AppButton,
    Avatar,
    EmptyState,
    FormField,
    IconButton,
    ScrollPage,
    clear_layout,
    elide_text,
    make_label,
    repolish,
)

_CONTENT_LIMIT = 200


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


def _friendly_when(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return "—"
    try:
        target = datetime.strptime(text, "%Y-%m-%d %H:%M")
    except ValueError:
        return text
    today = datetime.now().date()
    day = target.date()
    if day == today:
        return f"今天 {target.strftime('%H:%M')}"
    if day == today + timedelta(days=1):
        return f"明天 {target.strftime('%H:%M')}"
    if day.year == today.year:
        return target.strftime("%m-%d %H:%M")
    return target.strftime("%Y-%m-%d %H:%M")


def _same_reminder(a: dict[str, Any], b: dict[str, Any]) -> bool:
    keys = ("reminder_type", "user_id", "content", "time_str", "target_datetime_str")
    return all(str(a.get(k, "")) == str(b.get(k, "")) for k in keys)


class ReminderDialog(BaseDialog):
    """Add or edit one reminder.  ``submit`` receives the validated item."""

    def __init__(
        self,
        parent: QWidget | None,
        *,
        title: str = "添加提醒",
        users: list[tuple[str, str]],
        item: dict[str, Any] | None = None,
        submit: Callable[[dict[str, Any]], Any] | None = None,
        submit_label: str = "添加提醒",
    ) -> None:
        super().__init__(parent, title, width=520)
        self.result: dict[str, Any] | None = None
        self._submit = submit
        self._item = dict(item or {})
        self._users = list(users)
        self.resize(580, 560)

        # Recipient
        self.user_combo = QComboBox()
        current_user = str(self._item.get("user_id", "") or "")
        valid_users = {user for user, _prompt in self._users}
        for user, prompt in self._users:
            self.user_combo.addItem(f"{user} · {prompt}" if prompt else user, user)
        if current_user and current_user not in valid_users:
            self.user_combo.insertItem(0, f"{current_user}（不在监听列表）", current_user)
        if current_user:
            index = self.user_combo.findData(current_user)
            if index >= 0:
                self.user_combo.setCurrentIndex(index)
        self.body_layout.addWidget(
            FormField(
                "提醒对象",
                self.user_combo,
                "提醒会以 Bot 的身份发送给这个微信好友或群聊。",
            )
        )

        # Type toggle
        pill = QFrame()
        pill.setObjectName("pillFrame")
        pill_layout = QHBoxLayout(pill)
        pill_layout.setContentsMargins(4, 4, 4, 4)
        pill_layout.setSpacing(2)
        self.type_group = QButtonGroup(self)
        self.type_group.setExclusive(True)
        self.recurring_btn = AppButton(
            "重复提醒", "ghost", icon_name="timer", icon_tone="secondary", icon_size=15, height=32, object_name="navButton"
        )
        self.oneoff_btn = AppButton(
            "一次性提醒", "ghost", icon_name="calendar-clock", icon_tone="secondary", icon_size=15, height=32, object_name="navButton"
        )
        for index, button in enumerate((self.recurring_btn, self.oneoff_btn)):
            button.setCheckable(True)
            button.setMinimumWidth(118)
            self.type_group.addButton(button, index)
            pill_layout.addWidget(button)
        self.recurring_btn.setChecked(True)
        self.recurring_btn.clicked.connect(lambda: self._set_type("recurring"))
        self.oneoff_btn.clicked.connect(lambda: self._set_type("one-off"))
        type_holder = QWidget()
        type_holder_layout = QHBoxLayout(type_holder)
        type_holder_layout.setContentsMargins(0, 0, 0, 0)
        type_holder_layout.setSpacing(0)
        type_holder_layout.addWidget(pill)
        type_holder_layout.addStretch(1)
        self.body_layout.addWidget(
            FormField(
                "提醒类型",
                type_holder,
                "重复提醒每天在固定时间发送；一次性提醒只发送一次，过期后可在列表中删除。",
            )
        )

        # Time controls
        self.time_stack = QStackedWidget()
        recurring_page = QWidget()
        rl = QVBoxLayout(recurring_page)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        self.time_edit = QTimeEdit()
        self.time_edit.setDisplayFormat("HH:mm")
        self.time_edit.setTime(QTime(9, 0))
        self.time_edit.setFixedWidth(132)
        self.time_edit.setToolTip("每天发送提醒的时间（24 小时制）")
        rl.addWidget(FormField("每天提醒时间", self.time_edit, "每天到这个时间发送一次（24 小时制），例如 09:00。"))
        self.time_stack.addWidget(recurring_page)

        oneoff_page = QWidget()
        ol = QVBoxLayout(oneoff_page)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.setSpacing(0)
        self.datetime_edit = QDateTimeEdit()
        self.datetime_edit.setCalendarPopup(True)
        self.datetime_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.datetime_edit.setMinimumWidth(196)
        self.datetime_edit.setToolTip("发送一次提醒的日期与时间")
        default_dt = QDateTime.currentDateTime().addSecs(3600)
        default_dt.setTime(QTime(default_dt.time().hour(), default_dt.time().minute()))
        self.datetime_edit.setDateTime(default_dt)
        ol.addWidget(
            FormField(
                "提醒时间",
                self.datetime_edit,
                "到时间后发送一次，时间必须晚于当前时间；过期后会在列表中标记为「已过期」，可直接删除。",
            )
        )
        self.time_stack.addWidget(oneoff_page)
        self.body_layout.addWidget(self.time_stack)

        # Content
        self.content_edit = QTextEdit()
        self.content_edit.setAcceptRichText(False)
        self.content_edit.setTabChangesFocus(True)
        self.content_edit.setPlaceholderText("例如：记得喝水、该吃药啦、晚上八点开会，别迟到～")
        self.content_edit.setMinimumHeight(84)
        self.content_edit.setMaximumHeight(130)
        self.content_edit.textChanged.connect(self._on_content_changed)
        self.body_layout.addWidget(FormField("提醒内容", self.content_edit))
        counter_row = QHBoxLayout()
        counter_row.setContentsMargins(0, 0, 0, 0)
        counter_row.setSpacing(8)
        counter_row.addWidget(make_label("最多 200 个字符，Bot 会原样发送。", "fieldHint", wrap=True), 1)
        self.counter = make_label("0 / 200", "fieldHint")
        counter_row.addWidget(self.counter, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body_layout.addLayout(counter_row)

        self.error_label = make_label("", "errorText", wrap=True)
        self.error_label.setVisible(False)
        self.body_layout.addWidget(self.error_label)

        cancel = AppButton("取消", "secondary", height=36)
        cancel.clicked.connect(self.reject)
        self.add_footer_button(cancel)
        self.save_btn = AppButton(submit_label, "primary", icon_name="check", icon_tone="onAccent", height=36)
        self.save_btn.clicked.connect(self._submit_clicked)
        self.add_footer_button(self.save_btn)

        self.user_combo.currentIndexChanged.connect(lambda _i: self._clear_error())
        self._populate()
        self._set_type(str(self._item.get("reminder_type", "recurring")))

    # ------------------------------------------------------------------ populate
    def _populate(self) -> None:
        if not self._item:
            self.content_edit.setPlainText("")
            self._on_content_changed()
            return
        rtype = str(self._item.get("reminder_type", "recurring"))
        if rtype == "recurring":
            raw_time = str(self._item.get("time_str", "09:00") or "09:00")
            try:
                hour, minute = [int(part) for part in raw_time.split(":")[:2]]
                self.time_edit.setTime(QTime(max(0, min(23, hour)), max(0, min(59, minute))))
            except Exception:
                self.time_edit.setTime(QTime(9, 0))
        else:
            raw = str(self._item.get("target_datetime_str", "") or "")
            parsed = QDateTime.fromString(raw, "yyyy-MM-dd HH:mm")
            if parsed.isValid():
                self.datetime_edit.setDateTime(parsed)
        self.content_edit.setPlainText(str(self._item.get("content", "") or ""))
        self._on_content_changed()

    def _set_type(self, rtype: str) -> None:
        if rtype == "one-off":
            self.oneoff_btn.setChecked(True)
            self.time_stack.setCurrentIndex(1)
        else:
            self.recurring_btn.setChecked(True)
            self.time_stack.setCurrentIndex(0)
        self._clear_error()

    # ------------------------------------------------------------------ helpers
    def _clear_error(self) -> None:
        if self.error_label.isVisible() or self.error_label.text():
            self.error_label.setText("")
            self.error_label.setVisible(False)

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(True)

    def _on_content_changed(self) -> None:
        text = self.content_edit.toPlainText()
        if len(text) > _CONTENT_LIMIT:
            cursor = self.content_edit.textCursor()
            position = cursor.position()
            self.content_edit.blockSignals(True)
            self.content_edit.setPlainText(text[:_CONTENT_LIMIT])
            self.content_edit.blockSignals(False)
            cursor = self.content_edit.textCursor()
            cursor.setPosition(min(position, _CONTENT_LIMIT))
            self.content_edit.setTextCursor(cursor)
            text = text[:_CONTENT_LIMIT]
        self.counter.setText(f"{len(text)} / {_CONTENT_LIMIT}" + (" · 已达上限" if len(text) >= _CONTENT_LIMIT else ""))
        self._clear_error()

    # ------------------------------------------------------------------ submit
    def _submit_clicked(self) -> None:
        self._clear_error()
        rtype = "one-off" if self.oneoff_btn.isChecked() else "recurring"
        user = str(self.user_combo.currentData() or "")
        content = self.content_edit.toPlainText().strip()
        if not user:
            self._show_error("请选择要提醒的微信好友或群聊。")
            self.user_combo.setFocus()
            return
        if not content:
            self._show_error("提醒内容不能为空，写点想让 Bot 说的话吧。")
            self.content_edit.setFocus()
            return
        if len(content) > _CONTENT_LIMIT:
            self._show_error("提醒内容不能超过 200 个字符。")
            self.content_edit.setFocus()
            return
        if rtype == "recurring":
            item: dict[str, Any] = {
                "reminder_type": "recurring",
                "user_id": user,
                "time_str": self.time_edit.time().toString("HH:mm"),
                "content": content,
            }
        else:
            item = {
                "reminder_type": "one-off",
                "user_id": user,
                "target_datetime_str": self.datetime_edit.dateTime().toString("yyyy-MM-dd HH:mm"),
                "content": content,
            }
        try:
            clean = reminders.validate_reminder(item, require_listen_user=True)
        except Exception as exc:
            message = str(exc) or "提醒内容格式不正确，请检查后重试。"
            self._show_error(message)
            if "监听" in message or "用户" in message or "好友" in message or "群聊" in message:
                self.user_combo.setFocus()
            elif "时间" in message and "内容" not in message:
                if rtype == "one-off":
                    self.datetime_edit.setFocus()
                else:
                    self.time_edit.setFocus()
            else:
                self.content_edit.setFocus()
            return
        if clean.get("reminder_type") == "one-off":
            try:
                target = datetime.strptime(str(clean.get("target_datetime_str", "")), "%Y-%m-%d %H:%M")
            except ValueError:
                target = None
            if target is not None and target <= datetime.now():
                self._show_error("一次性提醒时间必须晚于当前时间，请把时间改到未来。")
                self.datetime_edit.setFocus()
                return
        if self._submit is not None:
            try:
                self.result = self._submit(clean)
            except Exception as exc:
                self._show_error(str(exc) or "保存提醒失败，请重试。")
                return
        else:
            self.result = clean
        self.accept()


class RemindersPage(ScrollPage):
    def __init__(self, window: Any) -> None:
        super().__init__(
            "定时提醒",
            "让 Bot 在指定时间给微信好友或群聊发送提醒",
            max_content_width=1040,
        )
        self.window_ref = window
        self._users: list[tuple[str, str]] = []
        self._items: list[dict[str, Any]] = []
        self._groups: dict[str, list[tuple[int, dict[str, Any]]]] = {"recurring": [], "one-off": []}
        self._load_error = ""
        self._note_action = "settings"
        self._build()
        self.finalize_layout()
        self.refresh()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        self.refresh_btn = IconButton("refresh-cw", "刷新提醒列表", tone="secondary", size=16, icon_size=16)
        self.refresh_btn.clicked.connect(self.refresh)
        self.header.add_action(self.refresh_btn)
        self.settings_btn = AppButton("提醒设置", "secondary", icon_name="settings", height=34)
        self.settings_btn.setToolTip("提醒开关、安静时段与语音提醒等选项位于「设置 → 记忆与提醒」")
        self.settings_btn.clicked.connect(lambda: self._call("show_page", "settings", section="memory"))
        self.header.add_action(self.settings_btn)
        self.add_btn = AppButton("添加提醒", "primary", icon_name="plus", icon_tone="onAccent", height=34)
        self.add_btn.clicked.connect(self._add)
        self.header.add_action(self.add_btn)

        # Info / warning note
        self.note_card = QFrame()
        self.note_card.setObjectName("cardFlat")
        note_layout = QHBoxLayout(self.note_card)
        note_layout.setContentsMargins(14, 10, 10, 10)
        note_layout.setSpacing(9)
        self.note_icon = IconLabel("info", "secondary", 16)
        note_layout.addWidget(self.note_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.note_label = make_label("", "hint", wrap=True)
        note_layout.addWidget(self.note_label, 1)
        self.note_btn = AppButton("提醒设置", "ghost", icon_name="arrow-up-right", icon_tone="secondary", icon_size=14, height=30)
        self.note_btn.clicked.connect(self._on_note_btn)
        note_layout.addWidget(self.note_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.add(self.note_card)

        self.body_host = QWidget()
        self.body_layout = QVBoxLayout(self.body_host)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(14)
        self.add(self.body_host)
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
                return str((fn() or {}).get("state", "stopped"))
            except Exception:
                return "stopped"
        return "stopped"

    # ------------------------------------------------------------------ layout width
    def _sync_content_width(self) -> None:
        """Pin the ScrollPage content to the viewport so cards do not collapse."""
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
            cfg = load_config()
        except Exception:
            cfg = {}
        listen = cfg.get("LISTEN_LIST", [])
        self._users = [
            (str(item[0]), str(item[1]))
            for item in listen
            if isinstance(item, (list, tuple)) and len(item) >= 2
        ]
        try:
            items = reminders.list_reminders()
            groups = reminders.group_by_type(items)
            self._load_error = ""
        except Exception as exc:
            items = []
            groups = {"recurring": [], "one-off": []}
            self._load_error = str(exc) or "读取提醒数据失败"
        self._items = items
        self._groups = groups
        self.add_btn.setEnabled(bool(self._users))
        if self._users:
            self.add_btn.setToolTip("添加一条定时提醒（重复或一次性）")
        else:
            self.add_btn.setToolTip("请先在「监听与用户」中添加监听对象")
        self._update_note(bool(cfg.get("ENABLE_REMINDERS", True)))
        self._rebuild_body()

    def on_shown(self) -> None:
        self.refresh()

    def _update_note(self, reminders_enabled: bool) -> None:
        state = self._bot_state()
        running = state in ("running", "starting")
        if not self._users:
            object_name, icon_name, tone = "warningCard", "triangle-alert", "warning"
            text = "还没有监听对象，暂时不能添加提醒。请先在「监听与用户」中添加要提醒的微信好友或群聊。"
            button_text, action = "去添加监听对象", "users"
        elif not reminders_enabled:
            object_name, icon_name, tone = "warningCard", "triangle-alert", "warning"
            text = "提醒功能已在设置中关闭，已添加的提醒不会发送。开启后 Bot 会自动重新加载提醒列表。"
            button_text, action = "去开启", "settings"
        else:
            object_name, icon_name, tone = "cardFlat", "info", "secondary"
            text = "提醒保存后立即生效：Bot 会自动重新加载提醒列表，无需重启 Bot。提醒开关、安静时段与语音提醒等选项位于设置中。"
            if not running:
                text += " Bot 当前未运行，提醒会在启动 Bot 后发送。"
            button_text, action = "提醒设置", "settings"
        if self.note_card.objectName() != object_name:
            self.note_card.setObjectName(object_name)
            repolish(self.note_card)
        self.note_icon.set_icon(icon_name, tone)
        self.note_label.setText(text)
        self.note_btn.setText(button_text)
        self.note_btn.setVisible(True)
        self._note_action = action

    def _on_note_btn(self) -> None:
        if self._note_action == "users":
            self._call("show_page", "users")
        else:
            self._call("show_page", "settings", section="memory")

    def _rebuild_body(self) -> None:
        clear_layout(self.body_layout)
        if self._load_error:
            card = QFrame()
            card.setObjectName("dangerCard")
            layout = QHBoxLayout(card)
            layout.setContentsMargins(14, 10, 10, 10)
            layout.setSpacing(9)
            layout.addWidget(IconLabel("circle-alert", "danger", 16), 0, Qt.AlignmentFlag.AlignTop)
            layout.addWidget(make_label(f"读取提醒列表失败：{self._load_error}", "errorText", wrap=True), 1)
            retry = AppButton("重试", "secondary", height=30)
            retry.clicked.connect(self.refresh)
            layout.addWidget(retry, 0, Qt.AlignmentFlag.AlignVCenter)
            self.body_layout.addWidget(card)

        if not self._items:
            card = QFrame()
            card.setObjectName("card")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(18, 16, 18, 16)
            layout.setSpacing(0)
            # Alignment-centre instead of stretches: word-wrapped description labels
            # then receive their full height instead of clipping the last line.
            layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            action = AppButton("添加提醒", "primary", icon_name="plus", icon_tone="onAccent", height=36)
            action.setEnabled(bool(self._users))
            if not self._users:
                action.setToolTip("请先在「监听与用户」中添加监听对象")
            action.clicked.connect(self._add)
            layout.addWidget(
                _prepare_empty_state(
                    EmptyState(
                        "bell",
                        "还没有定时提醒",
                        "添加一条提醒，Bot 会在指定时间给微信好友或群聊发送消息。保存后无需重启 Bot，会自动加载。",
                        action=action,
                    )
                )
            )
            self.body_layout.addWidget(card)
            return

        for rtype in ("recurring", "one-off"):
            self.body_layout.addWidget(self._build_section(rtype, self._groups.get(rtype, [])))
        self.body_layout.addStretch(1)

    def _build_section(self, rtype: str, rows: list[tuple[int, dict[str, Any]]]) -> QWidget:
        recurring = rtype == "recurring"
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(9)
        head.addWidget(IconLabel("timer" if recurring else "calendar-clock", "secondary", 18), 0, Qt.AlignmentFlag.AlignTop)
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(7)
        title_row.addWidget(make_label("重复提醒" if recurring else "一次性提醒", "cardTitle"))
        title_row.addWidget(make_label(f"{len(rows)} 条", "pill"), 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        title_col.addLayout(title_row)
        title_col.addWidget(
            make_label(
                "每天在固定时间发送，Bot 会自动重新加载修改。" if recurring else "到时间后只发送一次；过期后会标记为「已过期」，可直接删除。",
                "hint",
                wrap=True,
            )
        )
        head.addLayout(title_col, 1)
        layout.addLayout(head)

        rows_host = QVBoxLayout()
        rows_host.setContentsMargins(0, 0, 0, 0)
        rows_host.setSpacing(8)
        if not rows:
            empty = QFrame()
            empty.setObjectName("sectionCard")
            el = QHBoxLayout(empty)
            el.setContentsMargins(12, 11, 12, 11)
            el.setSpacing(8)
            el.addWidget(IconLabel("bell", "tertiary", 15))
            el.addWidget(
                make_label(
                    "还没有重复提醒，点击右上角「添加提醒」创建一条。" if recurring else "还没有一次性提醒，点击右上角「添加提醒」创建一条。",
                    "hint",
                    wrap=True,
                ),
                1,
            )
            rows_host.addWidget(empty)
        else:
            for index, item in rows:
                rows_host.addWidget(self._build_row(index, item))
        layout.addLayout(rows_host)
        return card

    def _build_row(self, index: int, item: dict[str, Any]) -> QWidget:
        frame = QFrame()
        frame.setObjectName("sectionCard")
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 10, 10, 10)
        layout.setSpacing(10)

        user = str(item.get("user_id", "") or "")
        layout.addWidget(Avatar(user or "?", 34), 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        content = make_label(str(item.get("content", "") or "（空内容）"), "fieldLabel", wrap=True)
        content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(content)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(6)
        meta_row.addWidget(IconLabel("users", "tertiary", 13), 0, Qt.AlignmentFlag.AlignVCenter)
        recurring = item.get("reminder_type") == "recurring"
        expired = bool(item.get("expired"))
        if recurring:
            time_str = str(item.get("time_str", "") or "")
            next_text = _friendly_when(str(item.get("next_time", "") or ""))
            meta_text = f"发给 {user} · 每天 {time_str} · 下次：{next_text}"
        else:
            target = str(item.get("target_datetime_str", "") or "")
            if expired:
                meta_text = f"发给 {user} · 原定 {target} · 已过期"
            else:
                meta_text = f"发给 {user} · 下次：{_friendly_when(target)}"
        meta_label = make_label(meta_text, "hint", wrap=True)
        meta_row.addWidget(meta_label, 1)
        if expired:
            meta_row.addWidget(make_label("已过期", "badgeDanger"), 0, Qt.AlignmentFlag.AlignVCenter)
        if not item.get("user_valid", True):
            badge = make_label("用户不在监听列表", "badgeWarning")
            badge.setToolTip("提醒对象不在当前监听列表中，Bot 不会发送这条提醒；可编辑改为其他监听对象，或删除。")
            meta_row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(meta_row)
        layout.addLayout(col, 1)

        edit_btn = IconButton("pencil", "编辑提醒", tone="secondary", size=16, icon_size=16)
        edit_btn.clicked.connect(lambda _=False, idx=index, it=item: self._edit(idx, it))
        layout.addWidget(edit_btn, 0, Qt.AlignmentFlag.AlignTop)
        delete_btn = IconButton("trash-2", "删除提醒", tone="danger", size=16, icon_size=16)
        delete_btn.clicked.connect(lambda _=False, idx=index, it=item: self._delete(idx, it))
        layout.addWidget(delete_btn, 0, Qt.AlignmentFlag.AlignTop)
        return frame

    # ------------------------------------------------------------------ actions
    def _resolve_index(self, item: dict[str, Any]) -> int | None:
        try:
            fresh_items = reminders.list_reminders()
            fresh_groups = reminders.group_by_type(fresh_items)
        except Exception:
            return None
        for rtype in ("recurring", "one-off"):
            for index, candidate in fresh_groups.get(rtype, []):
                if _same_reminder(candidate, item):
                    return index
        return None

    def _add(self) -> None:
        if not self._users:
            self._toast("还没有监听对象，请先在「监听与用户」中添加。", "warning")
            return

        def submit(clean: dict[str, Any]) -> dict[str, Any]:
            return reminders.add_reminder(clean)

        dialog = ReminderDialog(
            self.window_ref,
            title="添加提醒",
            users=self._users,
            submit=submit,
            submit_label="添加提醒",
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.refresh()
        self._call("on_data_changed")
        self._toast("提醒已添加，Bot 会自动重新加载。", "success")

    def _edit(self, index: int, item: dict[str, Any]) -> None:
        resolved = self._resolve_index(item)
        if resolved is None:
            self._toast("这条提醒已经不存在了，列表已刷新。", "warning")
            self.refresh()
            return

        def submit(clean: dict[str, Any]) -> dict[str, Any]:
            return reminders.update_reminder(resolved, clean)

        dialog = ReminderDialog(
            self.window_ref,
            title="编辑提醒",
            users=self._users,
            item=item,
            submit=submit,
            submit_label="保存修改",
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.refresh()
        self._call("on_data_changed")
        self._toast("提醒已更新，Bot 会自动重新加载。", "success")

    def _delete(self, index: int, item: dict[str, Any]) -> None:
        resolved = self._resolve_index(item)
        if resolved is None:
            self._toast("这条提醒已经不存在了，列表已刷新。", "warning")
            self.refresh()
            return
        user = str(item.get("user_id", "") or "")
        content = elide_text(str(item.get("content", "") or ""), 70)
        if item.get("reminder_type") == "recurring":
            when = f"每天 {item.get('time_str', '')}"
        else:
            when = str(item.get("target_datetime_str", "") or "—")
        message = f"确定删除发给「{user}」的这条提醒吗？\n\n时间：{when}\n内容：{content}\n\n删除后无法恢复。"
        if not confirm(
            self.window_ref,
            "删除提醒",
            message,
            confirm_text="删除提醒",
            cancel_text="取消",
            danger=True,
        ):
            return
        try:
            reminders.delete_reminder(resolved)
        except Exception as exc:
            error(self.window_ref, "删除失败", str(exc) or "删除提醒失败，请重试。")
            self.refresh()
            return
        self.refresh()
        self._call("on_data_changed")
        self._toast("提醒已删除。", "success")
