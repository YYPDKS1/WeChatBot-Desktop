# -*- coding: utf-8 -*-
"""Update notification dialog (4.7.0)."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt

from ui.dialogs import BaseDialog
from ui.icons import IconLabel
from ui.widgets import AppButton, make_label


class UpdateDialog(BaseDialog):
    """Shows release notes and lets the user download/open/ignore or postpone.

    The dialog never downloads or runs anything itself: it only records the
    chosen action in ``self.action`` (download/release/ignore/later) so the
    MainWindow can open the browser after the dialog closes.
    """

    def __init__(self, parent: Any, release: dict[str, Any], *, ignored: bool = False) -> None:
        latest = str(release.get("latest_version") or "").strip()
        current = str(release.get("current_version") or "").strip()
        title = f"发现新版本 v{latest}" if latest else "发现新版本"
        super().__init__(parent, title, width=540)
        self.action = "later"
        self.release = dict(release or {})

        top = make_label(f"当前版本 v{current or '?'}  →  最新版本 v{latest or '?'}", "cardSubtitle")
        self.body_layout.addWidget(top)

        self.body_layout.addWidget(IconLabel("sparkle", "secondary", 22))
        self.body_layout.addWidget(make_label(
            "新版本已发布，是否现在前往下载？应用不会自动下载或静默安装安装包。",
            "hint",
            wrap=True,
        ))

        name = str(release.get("release_name") or "").strip()
        if name:
            self.body_layout.addWidget(make_label(name, "cardTitle", wrap=True))
        published = str(release.get("published_at") or "").strip()
        if published:
            self.body_layout.addWidget(make_label(f"发布时间：{published}", "hint"))

        notes = str(release.get("notes") or "").strip()
        if not notes:
            notes = "该版本没有提供更新说明。"
        if len(notes) > 900:
            notes = notes[:900].rstrip() + "\n…"
        notes_label = make_label(notes, "dialogBody", wrap=True, selectable=True)
        notes_label.setMaximumWidth(500)
        self.body_layout.addWidget(notes_label)

        if ignored:
            self.body_layout.addWidget(make_label("你之前忽略了此版本的提示；仍可手动下载或查看发布页。", "hint", wrap=True))
        self.body_layout.addWidget(make_label(
            "下载后请自行运行安装包；覆盖安装不会删除你的本地数据（配置、提示词、记忆、聊天记录）。",
            "hint",
            wrap=True,
        ))

        # Footer: ignore / later / release page / download (primary last).
        ignore_btn = AppButton("忽略此版本", "ghost", height=36)
        ignore_btn.clicked.connect(self._ignore)
        self.add_footer_button(ignore_btn)

        later_btn = AppButton("稍后", "secondary", height=36)
        later_btn.clicked.connect(self.reject)
        self.add_footer_button(later_btn)

        if str(release.get("release_url") or "").strip():
            release_btn = AppButton("查看发布页", "secondary", icon_name="external-link", icon_tone="secondary",
                                    icon_size=13, height=36)
            release_btn.clicked.connect(self._release_page)
            self.add_footer_button(release_btn)

        has_asset = bool(str(release.get("asset_url") or "").strip())
        primary_text = "下载更新" if has_asset else "打开发布页"
        primary = AppButton(primary_text, "primary", icon_name="download" if has_asset else "external-link",
                            icon_tone="primary", icon_size=14, height=36)
        primary.setDefault(True)
        primary.clicked.connect(self._download if has_asset else self._release_page)
        self.add_footer_button(primary)
        self._primary = primary
        self.resize(600, 420)

    def _ignore(self) -> None:
        self.action = "ignore"
        self.accept()

    def _download(self) -> None:
        self.action = "download"
        self.accept()

    def _release_page(self) -> None:
        self.action = "release"
        self.accept()
