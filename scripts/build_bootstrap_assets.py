"""构建供安装器下载的小体积引导资源包 VoiceTrace-Bootstrap-Assets.zip（v1.32+）。

包含 SOFIA 的 4 个文件与 MediaPipe face_landmarker.task（共约 76.5 MB 原始大小），
用于替代安装过程中对 raw.githubusercontent.com / storage.googleapis.com 的直连依赖。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIRED = {
    "models/SOFIA/model.py": 8141,
    "models/SOFIA/model_config_RawNet.yaml": 343,
    "models/SOFIA/sofia_rawnet.pt": 6343746,
    "models/SOFIA/epoch_49.pth": 70531737,
    "models/mediapipe/face_landmarker.task": 3758596,
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=str(ROOT / "dist" / "VoiceTrace-Bootstrap-Assets.zip"))
    args = ap.parse_args()
    for rel, expected in REQUIRED.items():
        p = ROOT / rel
        if not p.exists() or p.stat().st_size != expected:
            print(f"缺少或大小不符：{rel}（期望 {expected}）", file=sys.stderr)
            return 1
    out = Path(args.output).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in REQUIRED:
            zf.write(ROOT / rel, rel)
    os.replace(tmp, out)
    h = hashlib.sha256(out.read_bytes()).hexdigest()
    out.with_name(out.name + ".sha256").write_text(f"{h}  {out.name}\n", encoding="utf-8")
    print(f"已生成：{out}（{out.stat().st_size / 1048576:.2f} MB）")
    print(f"SHA-256：{h}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())