# -*- coding: utf-8 -*-
"""Overview / control dashboard."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app import ai, contexts, data_ops, paths
from app.config_store import get_model_settings, load_config
from app.wechat_env import detect_wechat
from ui.icons import IconLabel
from ui.theme import theme
from ui.widgets import (
    AppButton,
    Avatar,
    Dot,
    IconButton,
    ScrollPage,
    StatCard,
    clear_layout,
    elide_text,
    make_label,
)
from ui.workers import run_task


def _section_card(icon_name: str, title: str, subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(12)
    header = QHBoxLayout()
    header.setContentsMargins(0, 0, 0, 0)
    header.setSpacing(9)
    header.addWidget(IconLabel(icon_name, "secondary", 18))
    title_col = QVBoxLayout()
    title_col.setContentsMargins(0, 0, 0, 0)
    title_col.setSpacing(1)
    title_col.addWidget(make_label(title, "cardTitle"))
    if subtitle:
        title_col.addWidget(make_label(subtitle, "hint", wrap=True))
    header.addLayout(title_col, 1)
    layout.addLayout(header)
    return card, layout


class DashboardPage(ScrollPage):
    def __init__(self, window: Any) -> None:
        super().__init__("工作台", "微信自动回复的运行状态与快捷入口", max_content_width=1080)
        self.window_ref = window
        self._status: dict[str, Any] = {"state": "stopped"}
        self._last_state = ""
        self._build()
        self.finalize_layout()
        theme.changed.connect(self.refresh)

    def _build(self) -> None:
        # Hero status card
        self.hero = QFrame()
        self.hero.setObjectName("card")
        hero_layout = QHBoxLayout(self.hero)
        hero_layout.setContentsMargins(22, 20, 22, 20)
        hero_layout.setSpacing(18)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(7)
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)
        self.status_dot = Dot("text_tertiary", 8)
        top_row.addWidget(self.status_dot)
        self.status_badge = make_label("未启动", "badgeMuted")
        top_row.addWidget(self.status_badge)
        top_row.addStretch(1)
        left.addLayout(top_row)
        self.hero_title = make_label("微信自动回复未启动", "pageTitle")
        left.addWidget(self.hero_title)
        self.hero_desc = make_label("登录电脑微信后启动 Bot，新的消息会自动交给角色回复。", "pageSubtitle", wrap=True)
        left.addWidget(self.hero_desc)
        self.hero_meta_row = QHBoxLayout()
        self.hero_meta_row.setContentsMargins(0, 2, 0, 0)
        self.hero_meta_row.setSpacing(7)
        self.hero_meta_row.addWidget(make_label("微信", "hint"))
        self.wechat_pill = make_label("检测中…", "pillOutline")
        self.hero_meta_row.addWidget(self.wechat_pill)
        self.hero_meta_row.addWidget(make_label("模型", "hint"))
        self.model_pill = make_label("—", "pillOutline")
        self.hero_meta_row.addWidget(self.model_pill)
        self.hero_meta_row.addStretch(1)
        left.addLayout(self.hero_meta_row)
        hero_layout.addLayout(left, 1)
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        right.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.primary_action = AppButton("启动 Bot", "primary", icon_name="play", icon_tone="onAccent", height=40)
        self.primary_action.setMinimumWidth(128)
        self.primary_action.clicked.connect(self._on_primary_action)
        right.addWidget(self.primary_action, 0, Qt.AlignmentFlag.AlignRight)
        self.secondary_action = AppButton("查看日志", "ghost", height=34)
        self.secondary_action.clicked.connect(lambda: self.window_ref.show_page("logs"))
        right.addWidget(self.secondary_action, 0, Qt.AlignmentFlag.AlignRight)
        hero_layout.addLayout(right)
        self.add(self.hero)

        # Setup checklist (hidden when configured)
        self.setup_card = QFrame()
        self.setup_card.setObjectName("warningCard")
        self._setup_layout = QVBoxLayout(self.setup_card)
        self._setup_layout.setContentsMargins(18, 14, 18, 14)
        self._setup_layout.setSpacing(9)
        self._setup_header = make_label("完成开始前的准备", "cardTitle")
        self._setup_layout.addWidget(self._setup_header)
        self._setup_steps = QVBoxLayout()
        self._setup_steps.setContentsMargins(0, 0, 0, 0)
        self._setup_steps.setSpacing(7)
        self._setup_layout.addLayout(self._setup_steps)
        self.add(self.setup_card)

        # Stats grid
        stats_row = QHBoxLayout()
        stats_row.setContentsMargins(0, 0, 0, 0)
        stats_row.setSpacing(12)
        self.stat_sessions = StatCard("users", "0", "监听会话", "微信好友与群聊")
        self.stat_prompts = StatCard("file-text", "0", "提示词角色", "每个角色独立人设")
        self.stat_memories = StatCard("brain", "0", "核心记忆", "跨对话记住重要的事")
        self.stat_reminders = StatCard("bell", "0", "定时提醒", "重复提醒与一次性提醒")
        for card in (self.stat_sessions, self.stat_prompts, self.stat_memories, self.stat_reminders):
            stats_row.addWidget(card, 1)
        self.add_layout(stats_row)

        # Two columns: model + wechat env
        cols = QHBoxLayout()
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(12)
        self.model_card, model_layout = _section_card("cpu", "对话模型（DeepSeek）", "DeepSeek 官方 API · 所有 AI 功能统一由 DeepSeek 提供")
        self.model_name = make_label("—", "cardTitle")
        model_layout.addWidget(self.model_name)
        self.model_meta = make_label("", "hint", wrap=True)
        model_layout.addWidget(self.model_meta)
        model_actions = QHBoxLayout()
        model_actions.setContentsMargins(0, 2, 0, 0)
        model_actions.setSpacing(8)
        self.test_btn = AppButton("测试连接", "secondary", icon_name="zap", height=34)
        self.test_btn.clicked.connect(self._test_connection)
        model_actions.addWidget(self.test_btn)
        self.model_settings_btn = AppButton("模型设置", "ghost", height=34)
        self.model_settings_btn.clicked.connect(lambda: self.window_ref.show_page("settings", section="chat"))
        model_actions.addWidget(self.model_settings_btn)
        model_actions.addStretch(1)
        model_layout.addLayout(model_actions)
        self.test_result = make_label("", "hint", wrap=True)
        self.test_result.setVisible(False)
        model_layout.addWidget(self.test_result)
        model_layout.addStretch(1)
        cols.addWidget(self.model_card, 1)

        self.env_card, env_layout = _section_card("monitor", "微信环境", "Bot 运行依赖的桌面客户端")
        self.env_rows = QVBoxLayout()
        self.env_rows.setContentsMargins(0, 0, 0, 0)
        self.env_rows.setSpacing(7)
        env_layout.addLayout(self.env_rows)
        env_actions = QHBoxLayout()
        env_actions.setContentsMargins(0, 2, 0, 0)
        env_actions.setSpacing(8)
        open_data = AppButton("打开数据目录", "secondary", icon_name="folder-open", height=34)
        open_data.clicked.connect(lambda: data_ops.open_in_explorer(paths.data_dir()))
        env_actions.addWidget(open_data)
        env_actions.addStretch(1)
        env_layout.addLayout(env_actions)
        env_layout.addStretch(1)
        cols.addWidget(self.env_card, 1)
        self.add_layout(cols)

        # Recent logs
        self.logs_card, logs_layout = _section_card("history", "最近动态", "Bot 的实时运行记录")
        self.logs_host = QVBoxLayout()
        self.logs_host.setContentsMargins(0, 0, 0, 0)
        self.logs_host.setSpacing(6)
        logs_layout.addLayout(self.logs_host)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        view_logs = AppButton("查看全部日志", "link", icon_name="arrow-up-right", icon_tone="secondary", height=28)
        view_logs.clicked.connect(lambda: self.window_ref.show_page("logs"))
        footer.addWidget(view_logs)
        footer.addStretch(1)
        logs_layout.addLayout(footer)
        self.add(self.logs_card)
        self.add_stretch()

    # ------------------------------------------------------------------ refresh
    def refresh(self) -> None:
        now = datetime.now()
        hour = now.hour
        greeting = "早上好" if 5 <= hour < 11 else "上午好" if 11 <= hour < 13 else "下午好" if 13 <= hour < 18 else "晚上好"
        self.header.set_title(greeting)
        self.header.set_subtitle(f"{now.strftime('%Y年%m月%d日')} · WeChatBot 工作台")
        cfg = load_config()
        settings = get_model_settings("chat")
        self.model_name.setText(settings.get("model") or "未配置模型")
        base_url = settings.get("base_url") or "未配置 API 地址"
        key = settings.get("api_key") or ""
        if key:
            masked = f"{key[:4]}••••••{key[-4:]}" if len(key) > 10 else "••••••"
        else:
            masked = "未填写"
        self.model_meta.setText(
            f"{base_url}\nAPI Key：{masked}\n上下文 {cfg.get('MAX_GROUPS', '—')} 轮 · 视觉 / 联网 / 辅助 / 论坛共用"
        )
        self.model_pill.setText(settings.get("model") or "未配置")
        self._refresh_env(cfg)
        self._refresh_stats()
        self._refresh_setup(cfg)
        self._refresh_logs()
        self.update_status(self.window_ref.bot_state())

    def _refresh_env(self, cfg: dict[str, Any]) -> None:
        clear_layout(self.env_rows)
        try:
            env = detect_wechat()
        except Exception as exc:
            env = {"level": "error", "message": f"检测微信环境失败：{exc}", "version": "", "running": False}
        self.wechat_pill.setText(env.get("version") or "未检测到")
        rows = [
            ("客户端版本", env.get("version") or "未检测到", env.get("level") == "ok"),
            ("运行状态", "已登录并运行" if env.get("running") else "未运行", bool(env.get("running"))),
            ("控制组件", env.get("component") or ("wechatauto / wxautox4" if env.get("level") != "error" else "等待环境"), env.get("level") != "error"),
            ("数据目录", str(paths.data_dir()), True),
        ]
        for label, value, ok in rows:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            row.addWidget(make_label(label, "hint"))
            row.addStretch(1)
            val = make_label(elide_text(value, 38), "cardSubtitle")
            val.setToolTip(value)
            row.addWidget(val)
            self.env_rows.addLayout(row)
        note = make_label(env.get("message", ""), "hint", wrap=True)
        self.env_rows.addWidget(note)

    def _refresh_stats(self) -> None:
        try:
            stats = data_ops.data_stats()
        except Exception:
            stats = {}
        self.stat_sessions.set_value(str(stats.get("listen_users", 0)))
        # Show the private/group split of the listening list at a glance.
        try:
            cfg = load_config()
            overrides = cfg.get("CHAT_TYPE_OVERRIDES", {}) or {}
            ctx_types: dict[str, str] = {}
            try:
                ctx_types = {c["user"]: c.get("chat_type", "friend") for c in contexts.context_overview()}
            except Exception:
                ctx_types = {}
            private = group = 0
            for item in cfg.get("LISTEN_LIST", []):
                if not isinstance(item, (list, tuple)) or not item:
                    continue
                name = str(item[0])
                kind = overrides.get(name) or ctx_types.get(name) or ("group" if "群" in name else "friend")
                if kind == "group":
                    group += 1
                else:
                    private += 1
            self.stat_sessions.set_value(str(stats.get("listen_users", 0)), f"私聊 {private} · 群聊 {group}")
        except Exception:
            self.stat_sessions.set_value(str(stats.get("listen_users", 0)), "微信好友与群聊")
        self.stat_prompts.set_value(str(stats.get("prompts", 0)))
        self.stat_memories.set_value(str(stats.get("core_memory_files", 0)))
        self.stat_reminders.set_value(str(stats.get("reminders", 0)))

    def _refresh_setup(self, cfg: dict[str, Any]) -> None:
        steps: list[tuple[str, str, str]] = []
        if not str(cfg.get("DEEPSEEK_API_KEY", "")).strip():
            steps.append(("填写 DeepSeek API Key", "在「设置 → 模型」里填入 DeepSeek API Key；视觉、联网、辅助与论坛会自动共用。", "去设置"))
        if not cfg.get("LISTEN_LIST"):
            steps.append(("添加监听对象", "在「监听与用户」里填写要自动回复的微信好友或群聊。", "去添加"))
        if not [p for p in paths.prompts_dir().glob("*.md")]:
            steps.append(("创建提示词角色", "在「提示词」里创建角色人设，并绑定给监听对象。", "去创建"))
        clear_layout(self._setup_steps)
        self.setup_card.setVisible(bool(steps))
        if not steps:
            return
        for title, desc, action in steps:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(9)
            row.addWidget(IconLabel("circle-dot", "warning", 16))
            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(1)
            text_col.addWidget(make_label(title, "fieldLabel"))
            text_col.addWidget(make_label(desc, "hint", wrap=True))
            row.addLayout(text_col, 1)
            btn = AppButton(action, "secondary", height=30)
            if action == "去设置":
                btn.clicked.connect(lambda: self.window_ref.show_page("settings", section="chat"))
            elif action == "去添加":
                btn.clicked.connect(lambda: self.window_ref.show_page("users"))
            else:
                btn.clicked.connect(lambda: self.window_ref.show_page("prompts"))
            row.addWidget(btn)
            self._setup_steps.addLayout(row)

    def _refresh_logs(self) -> None:
        clear_layout(self.logs_host)
        try:
            logs = self.window_ref.bot_runner.recent_logs(6)
        except Exception:
            logs = []
        if not logs:
            self.logs_host.addWidget(make_label("还没有运行日志。启动 Bot 后，这里的动态会实时更新。", "hint", wrap=True))
            return
        for entry in reversed(logs):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(10)
            level = str(entry.get("level", "INFO"))
            tone = {"ERROR": "danger", "CRITICAL": "danger", "WARNING": "warning"}.get(level, "tertiary")
            row.addWidget(IconLabel("circle-alert" if tone == "danger" else "triangle-alert" if tone == "warning" else "circle-dot", tone, 13))
            text = str(entry.get("message", ""))
            label = make_label(elide_text(text, 110), "hint")
            label.setToolTip(text)
            row.addWidget(label, 1)
            when = str(entry.get("time", ""))[-8:]
            row.addWidget(make_label(when, "hint"))
            self.logs_host.addLayout(row)

    # ------------------------------------------------------------------ status
    def _on_primary_action(self) -> None:
        state = self._status.get("state", "stopped")
        if state in ("running", "starting"):
            self.window_ref.stop_bot()
        elif state == "stopping":
            return
        else:
            self.window_ref.start_bot()

    def update_status(self, status: dict[str, Any]) -> None:
        self._status = status or {"state": "stopped"}
        state = self._status.get("state", "stopped")
        detail = self._status.get("detail", "")
        nickname = self._status.get("nickname", "")
        listen_count = len(load_config().get("LISTEN_LIST", []))
        if state == "running":
            self.status_dot.set_color("success_dot")
            self.status_badge.setText("运行中")
            self.status_badge.setObjectName("badgeSuccess")
            self.hero_title.setText("微信自动回复运行中")
            who = nickname or "已登录微信"
            self.hero_desc.setText(f"{who} · 正在监听 {listen_count} 个会话，新消息会自动交给角色回复。")
            self.primary_action.setText("停止 Bot")
            self.primary_action.set_theme_icon("square", "onAccent", 14)
            self.primary_action.setEnabled(True)
            self.secondary_action.setText("查看日志")
        elif state == "starting":
            self.status_dot.set_color("warning")
            self.status_badge.setText("启动中")
            self.status_badge.setObjectName("badgeWarning")
            self.hero_title.setText("正在连接微信…")
            self.hero_desc.setText(detail or "正在初始化微信接口与监听列表，通常只需要几秒。")
            self.primary_action.setText("停止启动")
            self.primary_action.set_theme_icon("square", "onAccent", 14)
            self.primary_action.setEnabled(True)
            self.secondary_action.setText("查看日志")
        elif state == "stopping":
            self.status_dot.set_color("warning")
            self.status_badge.setText("停止中")
            self.status_badge.setObjectName("badgeWarning")
            self.hero_title.setText("正在停止 Bot…")
            self.hero_desc.setText("正在保存状态并关闭微信监听。")
            self.primary_action.setText("停止中…")
            self.primary_action.setEnabled(False)
        elif state == "error":
            self.status_dot.set_color("danger")
            self.status_badge.setText("异常")
            self.status_badge.setObjectName("badgeDanger")
            self.hero_title.setText("Bot 未能正常运行")
            self.hero_desc.setText(detail or "进程意外退出，请查看运行日志了解原因。")
            self.primary_action.setText("重新启动")
            self.primary_action.set_theme_icon("play", "onAccent", 14)
            self.primary_action.setEnabled(True)
            self.secondary_action.setText("查看日志")
        else:
            self.status_dot.set_color("text_tertiary")
            self.status_badge.setText("未启动")
            self.status_badge.setObjectName("badgeMuted")
            self.hero_title.setText("微信自动回复未启动")
            self.hero_desc.setText("登录电脑微信后启动 Bot，新的消息会自动交给角色回复。")
            self.primary_action.setText("启动 Bot")
            self.primary_action.set_theme_icon("play", "onAccent", 14)
            self.primary_action.setEnabled(True)
            self.secondary_action.setText("查看日志")
        for label in (self.status_badge,):
            label.style().unpolish(label)
            label.style().polish(label)
        if state != self._last_state:
            self._last_state = state
            self._refresh_logs()
            self._refresh_stats()

    def _test_connection(self) -> None:
        self.test_btn.setEnabled(False)
        self.test_result.setVisible(True)
        self.test_result.setObjectName("hint")
        self.test_result.setText("正在测试连接…")
        self.test_result.style().unpolish(self.test_result)
        self.test_result.style().polish(self.test_result)

        def done(result: Any) -> None:
            self.test_btn.setEnabled(True)
            ok, message = result if isinstance(result, tuple) else (False, str(result))
            self.test_result.setObjectName("hint" if ok else "errorText")
            self.test_result.setText(message)
            self.test_result.style().unpolish(self.test_result)
            self.test_result.style().polish(self.test_result)

        def failed(message: str) -> None:
            self.test_btn.setEnabled(True)
            self.test_result.setObjectName("errorText")
            self.test_result.setText(f"测试失败：{message}")
            self.test_result.style().unpolish(self.test_result)
            self.test_result.style().polish(self.test_result)

        run_task(self, lambda: ai.test_connection("chat"), done, failed)

    def on_shown(self) -> None:
        self.refresh()
