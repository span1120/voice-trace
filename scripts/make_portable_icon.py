"""生成声鉴 VoiceTrace 便携版启动器图标（多尺寸 ICO）。用法：python scripts/make_portable_icon.py"""
from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "scripts" / "portable_icon.ico"


def main() -> None:
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # 深色圆角底板
    d.rounded_rectangle((16, 16, size - 16, size - 16), radius=112, fill=(10, 17, 30, 255),
                        outline=(45, 212, 191, 255), width=12)
    # 声纹/波形竖条
    bars = [(-220, 74), (-160, 140), (-100, 196), (-40, 250), (20, 176), (80, 220), (140, 132), (200, 66)]
    cx = size // 2
    cy = size // 2
    for dx, h in bars:
        w = 36
        x0 = cx + dx - w // 2
        d.rounded_rectangle((x0, cy - h // 2, x0 + w, cy + h // 2), radius=18,
                            fill=(45, 212, 191, 255))
    # 中央高亮条
    d.rounded_rectangle((cx - 18, cy - 150, cx + 18, cy + 150), radius=18, fill=(165, 243, 252, 255))
    # 下方扫描线
    d.line((112, 392, 400, 392), fill=(56, 189, 248, 200), width=10)
    img = img.resize((256, 256), Image.LANCZOS)
    img.save(OUT, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    print(f"icon saved: {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()