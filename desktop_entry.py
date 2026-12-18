# -*- coding: utf-8 -*-
"""WeChatBot Desktop entry point.

Usage:
    python desktop_entry.py          launch the native desktop app
    WeChatBot.exe --bot              run the WeChat worker process (internal)
"""
from __future__ import annotations

import os
import sys
import traceback


def _run_bot() -> int:
    from app.bot_mode import run_bot

    return run_bot()


def _run_gui() -> int:
    from PySide6.QtCore import QObject, QTimer, Signal
    from PySide6.QtGui import QFont, QIcon
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication

    from app import paths, store
    from ui.icons import logo_pixmap
    from ui.main_window import MainWindow
    from ui.theme import theme

    paths.ensure_data_layout()
    try:
        from app.config_store import ensure_config_complete

        ensure_config_complete()
    except Exception:
        pass

    app = QApplication(sys.argv)
    app.setApplicationName("WeChatBot")
    app.setApplicationDisplayName("WeChatBot")
    app.setOrganizationName("WeChatBot")
    app.setApplicationVersion(paths.APP_VERSION)
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Arial"])
    font.setPixelSize(14)
    app.setFont(font)
    try:
        app.setWindowIcon(QIcon(logo_pixmap(128, 1.0)))
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WeChatBot.Desktop.4")
        except Exception:
            pass

    # A Windows named mutex lets the installer/uninstaller detect a running
    # instance (AppMutex).  Keep the handle alive for the process lifetime.
    instance_mutex = None
    if os.name == "nt":
        try:
            import ctypes

            instance_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "WeChatBotDesktopMutex")
        except Exception:
            instance_mutex = None

    # Single instance: if another window is already running, ask it to show.
    instance_name = "WeChatBotDesktop_v4"
    probe = QLocalSocket()
    probe.connectToServer(instance_name)
    if probe.waitForConnected(250):
        try:
            probe.write(b"show")
            probe.flush()
            probe.waitForBytesWritten(250)
        except Exception:
            pass
        probe.abort()
        return 0
    try:
        QLocalServer.removeServer(instance_name)
    except Exception:
        pass

    class SingleInstance(QObject):
        activated = Signal()

        def __init__(self, parent: QObject | None = None) -> None:
            super().__init__(parent)
            self.server = QLocalServer(self)
            self.server.newConnection.connect(self._on_connection)
            self.server.listen(instance_name)

        def _on_connection(self) -> None:
            while self.server.hasPendingConnections():
                conn = self.server.nextPendingConnection()
                try:
                    conn.waitForReadyRead(150)
                    conn.readAll()
                except Exception:
                    pass
                try:
                    conn.disconnectFromServer()
                except Exception:
                    pass
            self.activated.emit()

    instance = SingleInstance(app)

    ui_settings = store.load_ui_settings()
    theme.set(str(ui_settings.get("theme", "light")), emit=False)

    window = MainWindow()
    instance.activated.connect(window._restore_from_tray)
    app.setQuitOnLastWindowClosed(window.tray is None)
    app.aboutToQuit.connect(window.cleanup)
    window.show()

    # Auto-start the bot if the user enabled it and configuration is ready.
    if ui_settings.get("auto_start_bot"):
        def _auto_start() -> None:
            try:
                issues = window.bot_runner.preflight()
            except Exception:
                return
            if any(i.get("level") == "error" for i in issues):
                return
            try:
                window.bot_runner.start()
            except Exception:
                return
            QTimer.singleShot(400, window._poll_bot)

        QTimer.singleShot(1200, _auto_start)

    return app.exec()


def main() -> int:
    argv = [a for a in sys.argv[1:]]
    if "--bot" in argv:
        return _run_bot()
    try:
        return _run_gui()
    except Exception:
        traceback.print_exc()
        try:
            from app import paths

            log_dir = paths.logs_dir()
            log_dir.mkdir(parents=True, exist_ok=True)
            with (log_dir / "startup_error.log").open("a", encoding="utf-8") as fh:
                fh.write(traceback.format_exc() + "\n")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
