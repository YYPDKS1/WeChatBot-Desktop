# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the single-file WeChatBot desktop application.

Build from the repository root:
    pyinstaller --clean --noconfirm WeChatBot.spec

Output: dist/WeChatBot.exe (one file).  User data lives under
%LOCALAPPDATA%\\WeChatBot and is seeded from the bundled ``defaults`` folder on
first launch; the app update never touches it.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, copy_metadata

ROOT = Path(os.getcwd()).resolve()

datas: list[tuple[str, str]] = []
binaries: list[tuple[str, str]] = []
hiddenimports: list[str] = []


def add_data(src: str, dst: str) -> None:
    path = ROOT / src
    if path.exists():
        datas.append((str(path), dst))
    else:
        print(f"[spec] optional data missing: {src}")


# --- bundled resources -----------------------------------------------------
add_data("assets/icons", "assets/icons")
add_data("assets/installer", "assets/installer")
add_data("assets/logo.svg", "assets")
add_data("assets/app.ico", "assets")
add_data("assets/icon_256.png", "assets")
add_data("assets/banner.png", "assets")
add_data("assets/wechat-support-qr.jpg", "assets")
add_data("assets/wechat-contact-qr.jpg", "assets")
add_data("defaults", "defaults")
add_data("LICENSE", ".")
add_data("LICENSE_COMPLIANCE.md", ".")
add_data("DEPENDENCIES.txt", ".")
add_data("THIRD_PARTY_NOTICES.md", ".")
add_data("readme.md", ".")
add_data("使用说明.md", ".")

# wxautox4_wechatbot validates its project licence against these marker files
# in the current working directory; BotRunner starts the worker with
# cwd=sys._MEIPASS and bot_mode.chdir()s there, so they must be bundled at the
# resource root.
add_data("LICENSE", ".")
add_data("config_editor.py", ".")
add_data("diagnostic_standalone", "diagnostic_standalone")

# --- third-party packages with compiled modules ---------------------------
# uiautomation loads its native DLLs (UIAutomationClient_VC140_X64.dll etc.)
# via ctypes from package_dir/bin; without collect_all the frozen EXE silently
# loses UIA and falls back to the slow/flaky OCR sender (messages may not send).
for package in ("wxautox4_wechatbot", "wxauto4", "comtypes", "uiautomation", "docx", "openpyxl", "pptx",
                # 4.9.0 语音：sounddevice 带 PortAudio DLL、soundcard 走 cffi、sherpa_onnx 带本机识别原生库
                "sounddevice", "soundcard", "cffi", "_cffi_backend", "sherpa_onnx"):
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
        datas += pkg_datas
        binaries += pkg_binaries
        hiddenimports += pkg_hidden
    except Exception as exc:  # package is optional / not installed
        print(f"[spec] collect_all({package}) skipped: {exc}")

for dist_name in ("wxautox4-wechatbot", "wxauto4", "wechatauto-replica",
                  "sherpa-onnx", "sherpa-onnx-core", "sounddevice", "SoundCard"):
    try:
        datas += copy_metadata(dist_name)
    except Exception as exc:
        print(f"[spec] metadata for {dist_name} skipped: {exc}")

# Application modules imported dynamically or by pages.
hiddenimports += [
    "bot",
    # Latest-WeChat compatibility backend (wechatauto-replica DB listener +
    # UIA/OCR sender).  wxbot.py adapts it to the wxauto-style API used by bot.
    "wxbot",
    "wechatauto",
    "wechatauto.wx",
    "wechatauto.param",
    "wechatauto.db",
    "wechatauto.media",
    "wechatauto.guia",
    "wechatauto.uia_driver",
    "wechatauto.moment",
    "wechatauto.recall",
    "wechatauto.auto_download",
    "wechatauto.accessibility",
    "uiautomation",
    # wechatauto.uia_driver -> accessibility.py imports numpy at module level;
    # excluding numpy makes the frozen UIA driver import fail and silently falls
    # back to OCR (messages stuck/failed). Keep numpy bundled.
    "numpy",
    "winrt",
    "winrt.windows.media.ocr",
    "winrt.windows.graphics.imaging",
    "winrt.windows.storage",
    "winrt.windows.foundation",
    "zstandard",
    "cryptography",
    "app.bot_mode",
    "app.bot_runner",
    "app.control_server",
    "app.config_store",
    "app.config_schema",
    "app.contexts",
    "app.data_ops",
    "app.deepseek",
    "app.imagegen",
    # 4.9.0 Breeze TTS 语音（语音消息 / 语音电话 / SenseVoice 识别）
    "app.voice",
    # 4.10.0 全局 Agent / 设置三模式 / 多服务商模型列表
    "app.wechat_agent",
    "app.settings_modes",
    "app.model_providers",
    "app.workspaces",
    "app.workspace_agent",
    "app.forum",
    "app.npc",
    "app.memory",
    "app.prompts",
    "app.reminders",
    "app.startup",
    "app.store",
    "app.wechat_env",
    "app.ai",
    "app.paths",
    "ui.main_window",
    "ui.pages.chat_page",
    "ui.pages.dashboard_page",
    "ui.pages.users_page",
    "ui.pages.prompts_page",
    "ui.pages.memory_page",
    "ui.pages.reminders_page",
    "ui.pages.forum_page",
    "ui.pages.logs_page",
    "ui.pages.settings_page",
    "openai",
    "httpx",
    "httpcore",
    "h11",
    "anyio._backends._asyncio",
    "jiter",
    "bs4",
    "lxml.etree",
    "lxml._elementpath",
    "PIL",
    "PIL.Image",
    "PIL.ImageGrab",
    "docx",
    "openpyxl",
    "pptx",
    "et_xmlfile",
    "xlsxwriter",
    "lxml",
    "lxml.etree",
    "lxml._elementpath",
    "psutil",
    "filelock",
    "pyautogui",
    "pyperclip",
    "win32clipboard",
    "win32gui",
    "win32ui",
    "win32con",
    "win32api",
    "winreg",
    "tkinter",
    "tkinter.ttk",
    "tkinter.constants",
    "tkinter.messagebox",
    "tkinter.filedialog",
]

# Keep the bundle lean and, critically, do NOT freeze config.py: the worker
# loads the user's live config.py from WECHATBOT_DATA_DIR.
excludes = [
    "config",
    "matplotlib",
    # NOTE: numpy is intentionally NOT excluded: wechatauto's UIA driver imports
    # wechatauto.accessibility, which imports numpy. Excluding it disables UIA in
    # the frozen EXE (4.5.0 bug: sends fell back to flaky OCR).
    "pandas",
    "scipy",
    # Optional wechatauto extras (WeChat Moments template matching / video
    # ffmpeg) are not used by WeChatBot; excluding them keeps the EXE lean.
    "cv2",
    "imageio",
    "imageio_ffmpeg",
    "IPython",
    "PyQt5",
    "PyQt6",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtUiTools",
    "PySide6.QtHelp",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtHttpServer",
    "PySide6.QtSpatialAudio",
    "PySide6.QtTextToSpeech",
    "PySide6.QtGraphs",
    "pytest",
    "playwright",
]

block_cipher = None

a = Analysis(
    ["desktop_entry.py"],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="WeChatBot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "app.ico"),
    version=str(ROOT / "tools" / "version_info.txt"),
)
