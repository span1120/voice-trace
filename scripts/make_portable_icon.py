"""由品牌图标生成声鉴 VoiceTrace 便携版启动器 ICO。

源图：static/assets/voicetrace-icon-1024.png
输出：scripts/portable_icon.ico（多尺寸，供 build_portable.ps1 的 /win32icon 使用）
用法：python scripts/make_portable_icon.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "static" / "assets" / "voicetrace-icon-1024.png"
OUT = ROOT / "scripts" / "portable_icon.ico"
SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def main() -> None:
    if not SRC.exists():
        raise SystemExit(f"找不到品牌图标：{SRC}（先运行 python scripts/make_brand_icons.py）")
    img = Image.open(SRC).convert("RGBA")
    img.save(OUT, format="ICO", sizes=SIZES)
    print(f"icon saved: {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()