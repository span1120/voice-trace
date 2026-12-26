"""生成声鉴 VoiceTrace 品牌图标各尺寸（网页 favicon / PWA / 桌面快捷方式 / 便携版 ICO）。

用法：python scripts/make_brand_icons.py
输入：static/assets/voicetrace-icon-1024.png（透明底 1:1 原图）
输出：static/assets/voicetrace-icon-{512,192,180}.png、favicon-32.png、
      static/assets/favicon.ico、scripts/portable_icon.ico
"""
from __future__ import annotations

from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "static" / "assets"
SOURCE = ASSETS / "voicetrace-icon-1024.png"
ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def main() -> None:
    if not SOURCE.exists():
        raise SystemExit(f"找不到图标原图：{SOURCE}")
    img = Image.open(SOURCE).convert("RGBA")
    if img.width != img.height:
        side = min(img.width, img.height)
        left = (img.width - side) // 2
        top = (img.height - side) // 2
        img = img.crop((left, top, left + side, top + side))
    for size, name in [(512, "voicetrace-icon-512.png"), (192, "voicetrace-icon-192.png"),
                       (180, "voicetrace-icon-180.png"), (32, "favicon-32.png")]:
        img.resize((size, size), Image.LANCZOS).save(ASSETS / name, optimize=True)
    ico_targets = [ASSETS / "favicon.ico", ROOT / "scripts" / "portable_icon.ico"]
    for target in ico_targets:
        img.save(target, format="ICO", sizes=ICO_SIZES)
    for p in [ASSETS / "voicetrace-icon-512.png", ASSETS / "voicetrace-icon-192.png",
              ASSETS / "voicetrace-icon-180.png", ASSETS / "favicon-32.png",
              ASSETS / "favicon.ico", ROOT / "scripts" / "portable_icon.ico"]:
        print(f"saved {p.relative_to(ROOT)} ({p.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
