# -*- coding: utf-8 -*-
"""Generate app icon + installer artwork from assets/logo.svg (dev tool)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def render_logo(size: int) -> Image.Image:
    app = QGuiApplication.instance() or QGuiApplication([])
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    QSvgRenderer(str(ROOT / "assets" / "logo.svg")).render(painter, QRectF(0, 0, size, size))
    painter.end()
    ptr = img.constBits()
    data = bytes(ptr)
    pil = Image.frombuffer("RGBA", (size, size), data, "raw", "BGRA", 0, 1).copy()
    return pil


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = [
        ("C:/Windows/Fonts/msyhbd.ttc" if bold else "C:/Windows/Fonts/msyh.ttc", 0),
        ("C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf", 0),
    ]
    for path, index in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size, index=index)
            except Exception:
                continue
    return ImageFont.load_default()


def main() -> None:
    assets = ROOT / "assets"
    installer = assets / "installer"
    installer.mkdir(parents=True, exist_ok=True)
    icon_sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    images = []
    for s in icon_sizes:
        im = render_logo(s)
        images.append(im)
        if s == 256:
            im.save(assets / "icon_256.png")
        if s == 64:
            im.save(assets / "icon_64.png")
    images[-1].save(assets / "app.ico", format="ICO", sizes=[(s, s) for s in icon_sizes])

    # Inno Setup sidebar image (164x314 BMP)
    W, H = 164, 314
    side = Image.new("RGB", (W, H), (13, 13, 13))
    d = ImageDraw.Draw(side)
    # subtle grid dots
    for y in range(24, H - 20, 18):
        for x in range(18, W - 12, 18):
            d.ellipse((x, y, x + 1, y + 1), fill=(45, 45, 45))
    logo = render_logo(82)
    side.paste(logo, ((W - 82) // 2, 56), logo)
    title_font = font(22, bold=True)
    sub_font = font(11)
    for text, f, y, color in (
        ("WeChatBot", title_font, 158, (255, 255, 255)),
        ("微信聊天机器人", sub_font, 192, (160, 160, 165)),
        ("DESKTOP", font(9, bold=True), 218, (110, 110, 116)),
    ):
        box = d.textbbox((0, 0), text, font=f)
        tw = box[2] - box[0]
        d.text(((W - tw) / 2, y), text, font=f, fill=color)
    d.line((40, 258, W - 40, 258), fill=(55, 55, 55), width=1)
    footer_font = font(9)
    for text, y, color in (("本地运行 · 数据私密", 270, (130, 130, 136)), ("v4.0.0", 288, (90, 90, 96))):
        box = d.textbbox((0, 0), text, font=footer_font)
        tw = box[2] - box[0]
        d.text(((W - tw) / 2, y), text, font=footer_font, fill=color)
    side.save(installer / "sidebar.bmp", format="BMP")

    # Inno Setup small image (55x55 BMP, white background)
    small = Image.new("RGB", (55, 55), (255, 255, 255))
    logo_s = render_logo(45)
    small.paste(logo_s, (5, 5), logo_s)
    small.save(installer / "small.bmp", format="BMP")

    # Header strip for README / docs (optional)
    hero = Image.new("RGBA", (1200, 320), (250, 250, 250, 255))
    logo_h = render_logo(150)
    hero.paste(logo_h, (80, 85), logo_h)
    dh = ImageDraw.Draw(hero)
    dh.text((270, 112), "WeChatBot", font=font(56, bold=True), fill=(13, 13, 13))
    dh.text((274, 190), "微信聊天机器人 · 桌面版", font=font(24), fill=(95, 95, 99))
    dh.text((274, 232), "黑白极简界面  ·  本地运行  ·  一个 App 搞定全部功能", font=font(16), fill=(140, 140, 146))
    hero.convert("RGB").save(assets / "banner.png")
    print("assets generated:", assets / "app.ico", installer / "sidebar.bmp", installer / "small.bmp")


if __name__ == "__main__":
    main()
