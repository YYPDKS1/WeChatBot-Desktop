# -*- coding: utf-8 -*-
"""Main desktop window: sidebar, page stack, tray, bot monitor and toast overlay."""
from __future__ import annotations

import os
import re
import threading
from datetime import datetime
from typing import Any

from PySide6.QtCore import QByteArray, QEvent, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app import contexts, data_ops, paths, store, updater, workspaces
from app.bot_runner import BotPreflightError, BotRunner
from app.config_store import ensure_config_complete
from ui.dialogs import alert, confirm, error, info
from ui.icons import IconLabel, icon_pixmap, logo_pixmap
from ui.pages.chat_page import ChatPage
from ui.pages.dashboard_page import DashboardPage
from ui.pages.forum_page import ForumPage
from ui.pages.logs_page import LogsPage
from ui.pages.memory_page import MemoryPage
from ui.pages.prompts_page import PromptsPage
from ui.pages.reminders_page import RemindersPage
from ui.pages.settings_page import SettingsPage
from ui.pages.users_page import UsersPage
from ui.theme import theme
from ui.update_dialog import UpdateDialog
from ui.widgets import (
    AppButton,
    ChatListItem,
    IconButton,
    LogoMark,
    ScrollPage,
    SidebarStatusCard,
    Toast,
    clear_layout,
    make_label,
)


class _UpdateBridge(QObject):
    """Carries background update-check results back to the GUI thread."""

    finished = Signal(dict, bool)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("WeChatBot")
        self.setWindowIcon(QIcon(logo_pixmap(64, 1.0)))
        self.resize(1360, 860)
        self.setMinimumSize(1100, 700)
        self._ui_settings = store.load_ui_settings()
        theme.set(str(self._ui_settings.get("theme", "light")), emit=False)

        self.bot_runner = BotRunner()
        try:
            # Give every known WeChat chat its own workspace folder up front.
            workspaces.ensure_known_workspaces()
        except Exception:
            pass
        self._status: dict[str, Any] = self.bot_runner.status()
        self._log_seq = self.bot_runner.latest_log_seq()
        self._active_recent: tuple[str, str] | None = None
        self._recent_widgets: dict[tuple[str, str], ChatListItem] = {}
        self._toast: Toast | None = None
        self._force_quit = False
        self._last_bot_state = "stopped"
        self._poll_count = 0
        self._tray_notice_shown = False
        self._pages: dict[str, QWidget] = {}
        self._nav_buttons: dict[str, AppButton] = {}

        self._build_ui()
        self._build_pages()
        self._build_tray()
        self._restore_geometry()
        self._apply_theme(initial=True)
        self._setup_timers()
        self._setup_shortcuts()
        self._update_status_ui(self._status, force=True)
        self.refresh_recent()
        self._update_theme_button()
        self._init_update_checker()

    # ------------------------------------------------------------------ updater
    def _init_update_checker(self) -> None:
        self._update_checking = False
        self._update_startup_checked = False
        self._update_bridge = _UpdateBridge(self)
        self._update_bridge.finished.connect(self._on_update_checked)
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(15 * 60 * 1000)
        self._update_timer.timeout.connect(self._maybe_auto_check_updates)
        self._update_timer.start()
        # Delay the startup check so the window paints first.
        self._update_start_timer = QTimer(self)
        self._update_start_timer.setSingleShot(True)
        self._update_start_timer.setInterval(3200)
        self._update_start_timer.timeout.connect(self._maybe_auto_check_updates)
        self._update_start_timer.start()

    def _maybe_auto_check_updates(self) -> None:
        """Auto check on startup (if enabled) and when the interval has elapsed."""
        if os.environ.get("WECHATBOT_DISABLE_UPDATE_CHECK"):
            return
        try:
            cfg = updater.auto_update_settings()
        except Exception:
            return
        if not cfg.get("enabled"):
            return
        if not getattr(self, "_update_startup_checked", False):
            self._update_startup_checked = True
            self._update_start_timer_ran = True
            if not cfg.get("on_startup", True):
                return
        try:
            if not updater.should_auto_check(cfg.get("interval_hours", updater.DEFAULT_INTERVAL_HOURS)):
                return
        except Exception:
            return
        self.check_updates(manual=False)

    def check_updates(self, manual: bool = False) -> None:
        """Check GitHub Releases in the background; safe to call from UI buttons."""
        if getattr(self, "_update_checking", False):
            if manual:
                self.show_toast("正在检查更新，请稍候…", "info")
            return
        self._update_checking = True
        if manual:
            self.show_toast("正在检查更新…", "info")
        bridge = self._update_bridge

        def _worker() -> None:
            try:
                result = updater.check_for_update(record=True)
            except Exception as exc:
                result = updater.error_result(exc)
            try:
                bridge.finished.emit(result, bool(manual))
            except Exception:
                pass

        threading.Thread(target=_worker, name="UpdateChecker", daemon=True).start()

    def _on_update_checked(self, result: Any, manual: bool = False) -> None:
        self._update_checking = False
        if not isinstance(result, dict):
            result = updater.error_result("更新检查返回异常")
        try:
            refresh = getattr(self.settings_page, "refresh_update_status", None)
            if callable(refresh):
                refresh()
        except Exception:
            pass
        status = str(result.get("status") or "")
        latest = str(result.get("latest_version") or "")
        try:
            state = updater.load_update_state()
        except Exception:
            state = {}
        ignored = str(state.get("ignored_version") or "")
        if status == "error":
            if manual:
                alert(
                    self,
                    "检查更新失败",
                    f"无法检查更新：{result.get('error') or '未知错误'}\n\n请检查网络连接后重试，或稍后再试。",
                    kind="warning",
                )
            return
        if status == "up_to_date":
            if manual:
                alert(
                    self,
                    "检查更新",
                    f"当前已是最新版本 v{result.get('current_version') or paths.APP_VERSION}。",
                    kind="success",
                )
            return
        if status == "update_available":
            if not manual and latest and ignored == latest:
                # User asked not to be reminded about this version.
                return
            dialog = UpdateDialog(self, result, ignored=bool(latest and ignored == latest))
            action = "later"
            try:
                dialog.exec()
                action = getattr(dialog, "action", "later")
            finally:
                try:
                    dialog.deleteLater()
                except Exception:
                    pass
            if action == "ignore" and latest:
                self.ignore_update_version(latest)
            elif action == "download":
                self.open_update_url(str(result.get("asset_url") or result.get("release_url") or ""))
            elif action == "release":
                self.open_update_url(str(result.get("release_url") or ""))
            return
        if manual:
            alert(self, "检查更新", "没有获得有效的更新检查结果，请稍后再试。", kind="warning")

    def open_update_url(self, url: str) -> bool:
        target = str(url or "").strip()
        if not re.match(r"^https?://", target, re.I):
            self.show_toast("更新链接无效", "warning")
            return False
        try:
            opened = bool(QDesktopServices.openUrl(QUrl(target)))
        except Exception:
            opened = False
        if not opened:
            try:
                QApplication.clipboard().setText(target)
            except Exception:
                pass
            self.show_toast("无法打开浏览器，已复制更新链接到剪贴板", "warning")
        return opened

    def ignore_update_version(self, version: str = "") -> None:
        try:
            normalized = updater.normalize_version(version)
            updater.set_ignored_version(normalized)
        except Exception as exc:
            self.show_toast(f"保存忽略版本失败：{exc}", "error")
            return
        try:
            refresh = getattr(self.settings_page, "refresh_update_status", None)
            if callable(refresh):
                refresh()
        except Exception:
            pass
        self.show_toast("已忽略该版本的更新提示" if normalized else "已恢复该版本的更新提示", "info")

    # ------------------------------------------------------------------ UI shell
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("appRoot")
        self.central = central
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(262)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(12, 14, 12, 10)
        side.setSpacing(8)
        root.addWidget(sidebar)

        # Brand row
        brand = QHBoxLayout()
        brand.setContentsMargins(6, 0, 4, 2)
        brand.setSpacing(9)
        brand.addWidget(LogoMark(30))
        brand_col = QVBoxLayout()
        brand_col.setContentsMargins(0, 0, 0, 0)
        brand_col.setSpacing(0)
        brand_col.addWidget(make_label("WeChatBot", "brandName"))
        brand_col.addWidget(make_label("微信聊天机器人", "hint"))
        brand.addLayout(brand_col, 1)
        ver = make_label(f"v{paths.APP_VERSION}", "pill")
        ver.setToolTip(f"WeChatBot Desktop {paths.APP_VERSION}")
        brand.addWidget(ver)
        side.addLayout(brand)

        self.new_chat_button = AppButton("新建对话", "primary", icon_name="square-pen", icon_tone="onAccent", icon_size=16, height=40, object_name="newChatButton")
        self.new_chat_button.setMinimumWidth(0)
        self.new_chat_button.clicked.connect(self.new_chat)
        side.addWidget(self.new_chat_button)

        # Middle scroll area (nav + recent)
        mid_scroll = QScrollArea()
        mid_scroll.setWidgetResizable(True)
        mid_scroll.setFrameShape(QFrame.Shape.NoFrame)
        mid_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        mid_scroll.setObjectName("sidebarScroll")
        mid_host = QWidget()
        mid_host.setObjectName("sidebarScrollContent")
        mid_layout = QVBoxLayout(mid_host)
        mid_layout.setContentsMargins(0, 4, 2, 8)
        mid_layout.setSpacing(3)
        mid_scroll.setWidget(mid_host)
        side.addWidget(mid_scroll, 1)

        nav_label = make_label("工作区", "sectionLabel")
        nav_label.setContentsMargins(8, 4, 0, 4)
        mid_layout.addWidget(nav_label)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        nav_items = [
            ("dashboard", "工作台", "layout-dashboard"),
            ("users", "监听与用户", "users"),
            ("prompts", "提示词", "file-text"),
            ("memory", "记忆", "brain"),
            ("reminders", "提醒", "bell"),
            ("forum", "角色论坛", "message-square-text"),
            ("logs", "运行日志", "terminal"),
            ("settings", "设置", "settings"),
        ]
        for page_id, label, icon_name in nav_items:
            button = self._make_nav_button(page_id, label, icon_name)
            mid_layout.addWidget(button)

        divider = QFrame()
        divider.setObjectName("sidebarSeparator")
        divider.setFixedHeight(1)
        divider.setContentsMargins(6, 0, 6, 0)
        holder = QHBoxLayout()
        holder.setContentsMargins(4, 7, 4, 5)
        holder.addWidget(divider)
        mid_layout.addLayout(holder)

        recent_header = QHBoxLayout()
        recent_header.setContentsMargins(8, 0, 4, 3)
        recent_header.setSpacing(4)
        recent_header.addWidget(make_label("最近对话", "sectionLabel"), 1)
        self.recent_refresh_btn = IconButton("refresh-cw", "刷新最近对话", tone="tertiary", size=14, icon_size=13)
        self.recent_refresh_btn.setFixedSize(26, 26)
        self.recent_refresh_btn.clicked.connect(self.refresh_recent)
        recent_header.addWidget(self.recent_refresh_btn)
        mid_layout.addLayout(recent_header)

        self.recent_host = QWidget()
        self.recent_layout = QVBoxLayout(self.recent_host)
        self.recent_layout.setContentsMargins(0, 0, 0, 0)
        self.recent_layout.setSpacing(1)
        mid_layout.addWidget(self.recent_host)
        mid_layout.addStretch(1)

        # Bottom: status + footer
        self.status_card = SidebarStatusCard()
        self.status_card.clicked.connect(lambda: self.show_page("dashboard"))
        side.addWidget(self.status_card)
        footer = QHBoxLayout()
        footer.setContentsMargins(3, 2, 3, 0)
        footer.setSpacing(2)
        self.theme_button = IconButton("moon", "切换深浅色主题", tone="secondary", size=16, icon_size=16)
        self.theme_button.clicked.connect(self.toggle_theme)
        footer.addWidget(self.theme_button)
        data_button = IconButton("folder-open", "打开数据目录", tone="secondary", size=16, icon_size=16)
        data_button.clicked.connect(lambda: data_ops.open_in_explorer(paths.data_dir()))
        footer.addWidget(data_button)
        workspace_button = IconButton("notebook-pen", "打开工作区根目录", tone="secondary", size=16, icon_size=16)
        workspace_button.clicked.connect(self._open_workspace_root)
        footer.addWidget(workspace_button)
        footer.addStretch(1)
        footer.addWidget(make_label(f"v{paths.APP_VERSION}", "hint"))
        side.addLayout(footer)

        # Main stack
        self.stack = QStackedWidget()
        self.stack.setObjectName("pageStack")
        root.addWidget(self.stack, 1)

    def _make_nav_button(self, page_id: str, label: str, icon_name: str) -> AppButton:
        button = AppButton(label, "ghost", icon_name=icon_name, icon_tone="secondary", icon_size=18, height=38, object_name="navButton")
        button.setCheckable(True)
        button.setMinimumWidth(0)
        button.clicked.connect(lambda _=False, p=page_id: self.show_page(p))
        button.toggled.connect(lambda checked, b=button, icon=icon_name: self._on_nav_toggled(b, icon, checked))
        self._nav_group.addButton(button)
        self._nav_buttons[page_id] = button
        return button

    def _on_nav_toggled(self, button: AppButton, icon_name: str, checked: bool) -> None:
        button.set_theme_icon(icon_name, "primary" if checked else "secondary", 18)

    def _build_pages(self) -> None:
        self.chat_page = ChatPage(self)
        self.dashboard_page = DashboardPage(self)
        self.users_page = UsersPage(self)
        self.prompts_page = PromptsPage(self)
        self.memory_page = MemoryPage(self)
        self.reminders_page = RemindersPage(self)
        self.forum_page = ForumPage(self)
        self.logs_page = LogsPage(self)
        self.settings_page = SettingsPage(self)
        self._pages = {
            "chat": self.chat_page,
            "dashboard": self.dashboard_page,
            "users": self.users_page,
            "prompts": self.prompts_page,
            "memory": self.memory_page,
            "reminders": self.reminders_page,
            "forum": self.forum_page,
            "logs": self.logs_page,
            "settings": self.settings_page,
        }
        for page in self._pages.values():
            self.stack.addWidget(page)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.new_chat)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=lambda: self.show_page("settings"))
        QShortcut(QKeySequence("Ctrl+L"), self, activated=lambda: self.show_page("logs"))

    # ------------------------------------------------------------------ navigation
    def _set_nav_checked(self, page_id: str | None) -> None:
        self._nav_group.setExclusive(False)
        for key, button in self._nav_buttons.items():
            button.setChecked(key == page_id)
        self._nav_group.setExclusive(True)

    def show_page(self, page_id: str, section: str | None = None) -> None:
        if page_id not in self._pages:
            return
        if page_id == "chat":
            return
        if self.chat_page._streaming and page_id != "chat":
            # Let generation continue in the background; no blocking here.
            pass
        self.stack.setCurrentWidget(self._pages[page_id])
        self._set_nav_checked(page_id)
        self._set_recent_active(None, None)
        page = self._pages[page_id]
        if page_id == "settings" and section:
            try:
                self.settings_page.show_section(section)
            except Exception:
                pass
        on_shown = getattr(page, "on_shown", None)
        if callable(on_shown):
            try:
                on_shown()
            except Exception:
                pass

    def _open_chat(self) -> None:
        self.stack.setCurrentWidget(self.chat_page)
        self._set_nav_checked(None)

    def new_chat(self) -> None:
        if self.chat_page._streaming:
            info(self, "正在生成", "请先等待当前回复完成，或点击停止按钮。")
            return
        self._open_chat()
        self.chat_page.new_session()

    def open_test_session(self, session_id: str) -> None:
        if self.chat_page._streaming:
            info(self, "正在生成", "请先等待当前回复完成，或点击停止按钮。")
            return
        session = store.get_session(session_id)
        if not session:
            self.show_toast("这个对话已经不存在了", "warning")
            self.refresh_recent()
            return
        self._open_chat()
        self.chat_page.open_session(session_id)

    def open_wechat_user(self, user: str) -> None:
        if self.chat_page._streaming:
            info(self, "正在生成", "请先等待当前回复完成，或点击停止按钮。")
            return
        self._open_chat()
        self.chat_page.open_wechat(user)

    def set_recent_active(self, kind: str | None, item_id: str | None) -> None:
        self._active_recent = (kind, item_id) if kind and item_id else None
        for key, widget in self._recent_widgets.items():
            try:
                widget.set_active(key == self._active_recent)
            except Exception:
                pass

    def _set_recent_active(self, kind: str | None, item_id: str | None) -> None:
        self.set_recent_active(kind, item_id)

    # ------------------------------------------------------------------ recent list
    def _short_time(self, raw: str) -> str:
        if not raw:
            return ""
        try:
            dt = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
            now = datetime.now()
            if dt.date() == now.date():
                return dt.strftime("%H:%M")
            if dt.year == now.year:
                return dt.strftime("%m-%d")
            return dt.strftime("%y-%m-%d")
        except Exception:
            return raw[5:16] if len(raw) >= 16 else raw

    def _add_recent_section(self, title: str, icon_name: str, count: int) -> None:
        """Small section header that keeps test / private / group chats apart."""
        host = QWidget()
        host.setObjectName("recentSection")
        lay = QHBoxLayout(host)
        lay.setContentsMargins(8, 9, 6, 2)
        lay.setSpacing(5)
        lay.addWidget(IconLabel(icon_name, "tertiary", 12))
        lay.addWidget(make_label(title, "sectionLabel"))
        if count:
            lay.addWidget(make_label(str(count), "hint"))
        lay.addStretch(1)
        self.recent_layout.addWidget(host)

    def _make_recent_item(self, row: dict[str, Any]) -> None:
        item = ChatListItem(
            row["title"],
            row["preview"],
            self._short_time(row["time"]),
            icon_name=row["icon"],
            active=(self._active_recent == (row["kind"], row["id"])),
        )
        item.setToolTip(f"{row['title']}\n{row['preview']}")
        item.clicked.connect(lambda k=row["kind"], i=row["id"]: self._on_recent_clicked(k, i))
        self.recent_layout.addWidget(item)
        self._recent_widgets[(row["kind"], row["id"])] = item

    def refresh_recent(self) -> None:
        clear_layout(self.recent_layout)
        self._recent_widgets = {}
        test_rows: list[dict[str, Any]] = []
        wechat_rows: list[dict[str, Any]] = []
        try:
            for s in store.list_sessions()[:5]:
                test_rows.append(
                    {
                        "kind": "test",
                        "id": s["id"],
                        "title": s.get("title") or "新对话",
                        "preview": s.get("preview") or "还没有消息",
                        "time": s.get("updated_at", ""),
                        "icon": "sparkles",
                    }
                )
        except Exception:
            pass
        try:
            for c in contexts.context_overview()[:20]:
                preview = c.get("preview") or ""
                if not preview:
                    preview = "还没有消息"
                is_group = str(c.get("chat_type", "friend")) == "group"
                wechat_rows.append(
                    {
                        "kind": "wechat",
                        "id": c["user"],
                        "title": c["user"],
                        "preview": preview,
                        "time": c.get("last_time", ""),
                        "icon": "users" if is_group else "message-circle",
                        "chat_type": "group" if is_group else "friend",
                    }
                )
        except Exception:
            pass
        wechat_rows.sort(key=lambda r: r.get("time", ""), reverse=True)
        private_rows = [r for r in wechat_rows if r["chat_type"] == "friend"][:5]
        group_rows = [r for r in wechat_rows if r["chat_type"] == "group"][:5]
        if not test_rows and not wechat_rows:
            hint = make_label("还没有对话。点击「新建对话」开始试聊，或等待微信消息；私聊和群聊会自动分开显示。", "hint", wrap=True)
            hint.setContentsMargins(8, 6, 6, 4)
            self.recent_layout.addWidget(hint)
            return
        if test_rows:
            self._add_recent_section("测试对话", "sparkles", len(test_rows))
            for row in test_rows:
                self._make_recent_item(row)
        if private_rows:
            self._add_recent_section("微信私聊", "message-circle", len(private_rows))
            for row in private_rows:
                self._make_recent_item(row)
        if group_rows:
            self._add_recent_section("微信群聊", "users", len(group_rows))
            for row in group_rows:
                self._make_recent_item(row)

    def _open_workspace_root(self) -> None:
        try:
            workspaces.ensure_known_workspaces()
            workspaces.open_in_explorer(workspaces.workspace_root())
        except Exception as exc:
            info(self, "无法打开工作区", str(exc))

    def _on_recent_clicked(self, kind: str, item_id: str) -> None:
        if kind == "test":
            self.open_test_session(item_id)
        else:
            self.open_wechat_user(item_id)

    def refresh_prompts(self) -> None:
        try:
            self.chat_page.refresh_prompts()
        except Exception:
            pass
        try:
            self.dashboard_page.refresh()
        except Exception:
            pass

    def on_data_changed(self) -> None:
        self.refresh_recent()
        self.refresh_prompts()
        self._update_status_ui(self._status, force=True)

    def on_data_reloaded(self) -> None:
        """After restore/import/reset, refresh everything that is visible."""
        try:
            ensure_config_complete()
        except Exception:
            pass
        self.refresh_recent()
        self.refresh_prompts()
        self.show_page("dashboard")
        self._update_theme_button()

    # ------------------------------------------------------------------ theme & geometry
    def _apply_native_frame(self) -> None:
        """Match the Windows 11 title bar to the active monochrome theme."""
        if os.name != "nt":
            return
        try:
            import ctypes

            hwnd = int(self.winId())
            dwmapi = ctypes.windll.dwmapi
            debug_lines: list[str] = []
            dark = 1 if theme.is_dark else 0
            dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(ctypes.c_int(dark)), ctypes.sizeof(ctypes.c_int))
            if theme.is_dark:
                caption = 0x00181717  # COLORREF 0x00BBGGRR for #171718
                text_color = 0x00F3F2F2
                border = 0x002D2A2A
            else:
                caption = 0x00F8F7F7
                text_color = 0x000D0D0D
                border = 0x00E8E7E7
            for attr, value in ((35, caption), (36, text_color), (34, border)):
                try:
                    c = ctypes.c_uint(value)
                    res = dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(c), ctypes.sizeof(c))
                    debug_lines.append(f"attr {attr} value {value:#x} res {res}")
                except Exception as exc:
                    debug_lines.append(f"attr {attr} error {exc}")
            # DWM caches the non-client frame; force a frame refresh so the new
            # caption color is applied immediately and not on the next redraw.
            try:
                user32 = ctypes.windll.user32
                # SWP_NOACTIVATE 必须带上：SetWindowPos 会激活目标窗口，若在模态对话框
                # （如「撤销修改」确认弹窗）打开时执行，会把焦点从弹窗抢回主窗口；主窗口
                # 的 WindowActivate 又会在 changeEvent 里再次排队 _apply_native_frame，
                # 形成两个窗口反复抢焦点的死循环，导致弹窗按钮点不动、关不掉。
                SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_FRAMECHANGED, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0004, 0x0020, 0x0010
                user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
                try:
                    user32.RedrawWindow(hwnd, None, None, 0x0001 | 0x0004 | 0x0100 | 0x0080)
                except Exception:
                    pass
                debug_lines.append("SetWindowPos ok")
            except Exception as exc:
                debug_lines.append(f"SetWindowPos error {exc}")
            if os.environ.get("WECHATBOT_DEBUG_FRAME"):
                try:
                    with (paths.logs_dir() / "frame_debug.log").open("a", encoding="utf-8") as fh:
                        fh.write(f"hwnd={hwnd} dark={dark} active={self.isActiveWindow()} " + "; ".join(debug_lines) + "\n")
                except Exception:
                    pass
        except Exception:
            pass

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        # DWM sometimes overrides caption attributes when the frame first
        # activates; re-apply shortly after show as well as immediately.
        for delay in (0, 350, 1000, 2200, 3600):
            QTimer.singleShot(delay, self._apply_native_frame)

    def changeEvent(self, event: Any) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QEvent.Type.ActivationChange, QEvent.Type.WindowActivate) and self.isActiveWindow():
            # 有模态对话框（确认/提示弹窗）打开时不刷新主窗口边框：此时主窗口不应处于激活态，
            # 若因为句柄调用被动激活，再排队 _apply_native_frame 会和弹窗反复抢焦点。
            if QApplication.activeModalWidget() is not None:
                return
            QTimer.singleShot(0, self._apply_native_frame)
            QTimer.singleShot(180, self._apply_native_frame)

    def _apply_theme(self, initial: bool = False) -> None:
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.stylesheet())
        QTimer.singleShot(0, self._apply_native_frame)
        QTimer.singleShot(160, self._apply_native_frame)
        self._update_theme_button()
        self._update_status_ui(self._status, force=True)
        if not initial:
            current = self.stack.currentWidget()
            if current is self.chat_page:
                pass
            elif current is self.dashboard_page:
                self.dashboard_page.refresh()
            else:
                refresh = getattr(current, "refresh", None)
                if callable(refresh):
                    try:
                        refresh()
                    except Exception:
                        pass

    def _update_theme_button(self) -> None:
        if theme.is_dark:
            self.theme_button.set_theme_icon("sun", "secondary", 16)
            self.theme_button.setToolTip("切换到浅色主题")
        else:
            self.theme_button.set_theme_icon("moon", "secondary", 16)
            self.theme_button.setToolTip("切换到深色主题")

    def toggle_theme(self) -> None:
        new_name = theme.toggle()
        store.save_ui_settings({"theme": new_name})
        self._apply_theme()

    def _restore_geometry(self) -> None:
        raw = self._ui_settings.get("window_geometry", "")
        if raw:
            try:
                self.restoreGeometry(QByteArray.fromBase64(raw.encode("ascii")))
            except Exception:
                pass

    def _save_geometry(self) -> None:
        try:
            raw = bytes(self.saveGeometry().toBase64()).decode("ascii")
            self._ui_settings = store.save_ui_settings({"window_geometry": raw})
        except Exception:
            pass

    # ------------------------------------------------------------------ toast
    def show_toast(self, message: str, kind: str = "success") -> None:
        try:
            if self._toast is not None:
                self._toast.deleteLater()
        except Exception:
            pass
        toast = Toast(self.central, message, kind)
        self._toast = toast
        toast.reposition()
        QTimer.singleShot(2800, lambda t=toast: self._hide_toast(t))

    def _hide_toast(self, toast: Toast) -> None:
        if self._toast is toast:
            self._toast = None
            try:
                toast.deleteLater()
            except Exception:
                pass

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._toast is not None:
            self._toast.reposition()

    # ------------------------------------------------------------------ tray
    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return
            tray = QSystemTrayIcon(QIcon(logo_pixmap(64, 1.0)), self)
            tray.setToolTip("WeChatBot · 微信聊天机器人")
            menu = QMenu(self)
            show_action = QAction("显示主窗口", menu)
            show_action.triggered.connect(self._restore_from_tray)
            menu.addAction(show_action)
            menu.addSeparator()
            self.tray_start_action = QAction("启动 Bot", menu)
            self.tray_start_action.triggered.connect(self.start_bot)
            menu.addAction(self.tray_start_action)
            self.tray_stop_action = QAction("停止 Bot", menu)
            self.tray_stop_action.triggered.connect(self.stop_bot)
            menu.addAction(self.tray_stop_action)
            menu.addSeparator()
            quit_action = QAction("退出 WeChatBot", menu)
            quit_action.triggered.connect(self.quit_app)
            menu.addAction(quit_action)
            tray.setContextMenu(menu)
            tray.activated.connect(self._on_tray_activated)
            tray.show()
            self.tray = tray
        except Exception:
            self.tray = None

    def _on_tray_activated(self, reason: Any) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _update_tray(self, status: dict[str, Any]) -> None:
        if self.tray is None:
            return
        state = status.get("state", "stopped")
        labels = {"running": "运行中", "starting": "启动中", "stopping": "停止中", "error": "异常", "stopped": "未启动"}
        self.tray.setToolTip(f"WeChatBot · {labels.get(state, '未启动')}")
        try:
            self.tray_start_action.setEnabled(state in ("stopped", "error"))
            self.tray_stop_action.setEnabled(state in ("running", "starting"))
        except Exception:
            pass

    # ------------------------------------------------------------------ bot control & polling
    def _setup_timers(self) -> None:
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(400)
        self._poll_timer.timeout.connect(self._poll_bot)
        self._poll_timer.start()

    def _poll_bot(self) -> None:
        try:
            status = self.bot_runner.poll()
        except Exception:
            return
        previous = self._last_bot_state
        self._status = status
        state = status.get("state", "stopped")
        self._update_status_ui(status)
        self._poll_count += 1
        # Ingest new logs.
        try:
            new_logs = self.bot_runner.get_logs(self._log_seq)
        except Exception:
            new_logs = []
        if new_logs:
            self._log_seq = max(self._log_seq, max(int(x.get("seq", 0)) for x in new_logs))
            try:
                self.logs_page.ingest(new_logs)
            except Exception:
                pass
            if self.stack.currentWidget() is self.dashboard_page:
                try:
                    self.dashboard_page._refresh_logs()
                except Exception:
                    pass
        if state != previous:
            self._last_bot_state = state
            if state == "running":
                who = status.get("nickname") or "微信"
                self.show_toast(f"Bot 已启动 · {who}", "success")
                if self.tray is not None:
                    self.tray.showMessage("WeChatBot 已启动", f"{who} 正在监听微信消息", QSystemTrayIcon.MessageIcon.Information, 2500)
            elif state == "error":
                detail = status.get("detail") or "Bot 异常退出"
                self.show_toast(detail, "error")
                if self.tray is not None:
                    self.tray.showMessage("WeChatBot 异常", detail, QSystemTrayIcon.MessageIcon.Warning, 3500)
            elif state == "stopped" and previous in ("error",):
                self.show_toast("Bot 已停止", "info")
            try:
                if self.stack.currentWidget() is self.dashboard_page:
                    self.dashboard_page.update_status(status)
            except Exception:
                pass
        elif self._poll_count % 8 == 0 and self.stack.currentWidget() is self.dashboard_page:
            try:
                self.dashboard_page.update_status(status)
            except Exception:
                pass

    def _update_status_ui(self, status: dict[str, Any], force: bool = False) -> None:
        state = status.get("state", "stopped")
        detail = status.get("detail", "")
        try:
            self.status_card.set_state(state, detail)
        except Exception:
            pass
        try:
            self._update_tray(status)
        except Exception:
            pass
        try:
            if self.stack.currentWidget() is self.dashboard_page or force:
                self.dashboard_page.update_status(status)
        except Exception:
            pass

    def bot_state(self) -> dict[str, Any]:
        return self._status

    def start_bot(self) -> None:
        try:
            issues = self.bot_runner.preflight()
        except Exception as exc:
            error(self, "启动检查失败", str(exc))
            return
        errors = [i for i in issues if i.get("level") == "error"]
        warnings = [i for i in issues if i.get("level") == "warning"]
        if errors:
            alert(self, "还不能启动 Bot", "\n\n".join(i["message"] for i in errors), kind="warning", button_text="去处理")
            return
        if warnings:
            message = "\n\n".join(i["message"] for i in warnings)
            if not confirm(self, "启动前请注意", message + "\n\n仍然要现在启动 Bot 吗？", confirm_text="仍然启动", cancel_text="先检查"):
                return
        try:
            ok, message = self.bot_runner.start()
        except BotPreflightError as exc:
            alert(self, "还不能启动 Bot", "\n\n".join(i["message"] for i in exc.issues), kind="warning")
            return
        except Exception as exc:
            error(self, "启动失败", str(exc))
            return
        if not ok:
            alert(self, "启动失败", message, kind="error")
            return
        self.show_toast("正在启动 Bot…", "info")
        self._last_bot_state = "starting"
        QTimer.singleShot(250, self._poll_bot)

    def stop_bot(self) -> None:
        state = self._status.get("state", "stopped")
        if state in ("stopped", "stopping"):
            return
        self.show_toast("正在停止 Bot…", "info")
        from ui.workers import run_task

        def done(_result: Any) -> None:
            self._last_bot_state = "stopped"
            self._poll_bot()
            self.show_toast("Bot 已停止", "success")

        def failed(message: str) -> None:
            self._poll_bot()
            self.show_toast(f"停止 Bot 时出现问题：{message}", "error")

        run_task(self, self.bot_runner.stop, done, failed)

    def restart_bot(self) -> None:
        if self._status.get("state") in ("running", "starting"):
            self.stop_bot()
            QTimer.singleShot(900, self.start_bot)
        else:
            self.start_bot()

    # ------------------------------------------------------------------ close & quit
    def _bot_is_active(self) -> bool:
        return self._status.get("state") in ("running", "starting", "stopping")

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self._save_geometry()
        settings = store.load_ui_settings()
        if self._force_quit:
            try:
                self.bot_runner.shutdown()
            except Exception:
                pass
            event.accept()
            return
        use_tray = bool(self.tray is not None and settings.get("close_to_tray", True))
        if use_tray:
            event.ignore()
            self.hide()
            if not self._tray_notice_shown and self.tray is not None:
                self._tray_notice_shown = True
                try:
                    self.tray.showMessage("WeChatBot 仍在后台运行", "点击托盘图标可以重新打开窗口；右键可退出。", QSystemTrayIcon.MessageIcon.Information, 3000)
                except Exception:
                    pass
            return
        if not self._confirm_exit():
            event.ignore()
            return
        self._force_quit = True
        try:
            self.bot_runner.shutdown()
        except Exception:
            pass
        event.accept()

    def _confirm_exit(self) -> bool:
        if self._bot_is_active():
            return confirm(
                self,
                "退出 WeChatBot",
                "Bot 正在运行，退出应用会同时停止自动回复。\n\n确定要退出吗？",
                confirm_text="退出并停止 Bot",
                cancel_text="取消",
                danger=True,
            )
        return True

    def quit_app(self) -> None:
        self._save_geometry()
        if self._bot_is_active():
            if not self._confirm_exit():
                return
        self._force_quit = True
        try:
            self.bot_runner.shutdown()
        except Exception:
            pass
        if self.tray is not None:
            self.tray.hide()
        try:
            self.close()
        finally:
            QApplication.quit()

    def cleanup(self) -> None:
        try:
            self._poll_timer.stop()
        except Exception:
            pass
        try:
            self.bot_runner.shutdown()
        except Exception:
            pass
