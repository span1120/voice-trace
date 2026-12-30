"""构建 Windows「一键整合安装包」VoiceTrace-OneClick-Setup.zip（v1.32+）。

包含完整源码、批处理入口、多镜像下载器、安装脚本，以及 SOFIA / MediaPipe 小体积必需模型，
但不包含 PyTorch/CUDA 运行库与约 6 GB 大模型（这些由安装器自动多镜像断点下载）。

用法：
    python scripts/build_oneclick_package.py
    python scripts/build_oneclick_package.py --output dist/VoiceTrace-OneClick-Setup.zip
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import zipfile
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
REQUIRED_ASSETS = {
    "models/SOFIA/model.py": 8141,
    "models/SOFIA/model_config_RawNet.yaml": 343,
    "models/SOFIA/sofia_rawnet.pt": 6343746,
    "models/SOFIA/epoch_49.pth": 70531737,
    "models/mediapipe/face_landmarker.task": 3758596,
}

ROOT_FILES = [
    "app.py", "lite_app.py", "voice_trace_compute.py", "VERSION", "requirements.txt", "requirements-lite.txt", "LICENSE",
    "README.md", "README_EN.md", "快速上手.txt", "配置清单.md",
    "MODELS.md", "TECHNICAL_REPORT.md", "CHANGELOG.md", "RELEASE_NOTES.md",
    "THIRD_PARTY_NOTICES.md", "CITATION.cff", "SECURITY.md", "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md", "GOVERNANCE.md", "SUPPORT.md", "ROADMAP.md",
    ".env.example", "一键安装并启动.bat", "安装声鉴.bat", "启动声鉴.bat", "停止声鉴.bat",
    "安装到D盘并创建快捷方式.bat",
]
DIRS = ["core", "static", "scripts", "data/demos", "compute_kit", "deploy", "docs"]
EXTRA_FILES = [
    ("scripts/oneclick_readme.txt", "安装说明.txt"),
]
SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache"}
SKIP_SUFFIXES = {".pyc", ".pyo"}


def app_version() -> str:
    text = (ROOT / "core" / "config.py").read_text(encoding="utf-8")
    m = re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']', text)
    if not m:
        raise SystemExit("无法从 core/config.py 解析 APP_VERSION")
    return m.group(1)


def check_assets() -> None:
    problems = []
    for rel, expected in REQUIRED_ASSETS.items():
        p = ROOT / rel
        if not p.exists():
            problems.append(f"缺少 {rel}")
        elif p.stat().st_size != expected:
            problems.append(f"{rel} 大小不符：{p.stat().st_size} != {expected}")
    for rel in (
        "static/float.html", "static/float.css", "static/float.js",
        "core/float_clips.py", "core/float_launcher.py",
        "scripts/float_window.cs",
        "scripts/float_host/Microsoft.Web.WebView2.Core.dll",
        "scripts/float_host/Microsoft.Web.WebView2.WinForms.dll",
        "scripts/float_host/WebView2Loader.dll",
    ):
        if not (ROOT / rel).exists():
            problems.append(f"缺少悬浮窗必需文件 {rel}")
    if problems:
        raise SystemExit("整合包必需的小模型资源不完整：\n  " + "\n  ".join(problems)
                         + "\n请先运行 scripts/setup_models.py 补齐（或从发行版下载 Bootstrap 资源包）。")


def collect_files() -> list[tuple[Path, str]]:
    items: list[tuple[Path, str]] = []
    for name in ROOT_FILES:
        p = ROOT / name
        if p.exists() and p.is_file():
            items.append((p, name))
        else:
            print(f"WARN 缺少根目录文件（跳过）：{name}", file=sys.stderr)
    for d in DIRS:
        base = ROOT / d
        if not base.exists():
            print(f"WARN 缺少目录（跳过）：{d}", file=sys.stderr)
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [dn for dn in dirnames if dn not in SKIP_DIR_NAMES and dn != ".git"]
            for fn in filenames:
                fp = Path(dirpath) / fn
                if fp.suffix.lower() in SKIP_SUFFIXES:
                    continue
                rel = fp.relative_to(ROOT).as_posix()
                items.append((fp, rel))
    for rel, expected in REQUIRED_ASSETS.items():
        items.append((ROOT / rel, rel))
    for src_rel, arc_rel in EXTRA_FILES:
        p = ROOT / src_rel
        if p.exists():
            items.append((p, arc_rel))
    # 去重（按 zip 内路径）
    seen: set[str] = set()
    out: list[tuple[Path, str]] = []
    for p, arc in sorted(items, key=lambda x: x[1]):
        if arc in seen:
            continue
        seen.add(arc)
        out.append((p, arc))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=str(ROOT / "dist" / "VoiceTrace-OneClick-Setup.zip"))
    ap.add_argument("--no-sha256", action="store_true")
    args = ap.parse_args()

    version = app_version()
    check_assets()
    files = collect_files()
    out = Path(args.output).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")

    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p, arc in files:
            # 只把安装说明里的版本占位符替换掉
            if arc == "安装说明.txt":
                data = p.read_text(encoding="utf-8").replace("{{APP_VERSION}}", version).encode("utf-8")
                zi = zipfile.ZipInfo(arc, date_time=(2026, 12, 28, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(zi, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            elif arc.lower().endswith(".ps1"):
                # Windows PowerShell 5.1 会把无 BOM 的 UTF-8 脚本按 ANSI 解码，中文引号会吞掉闭合符号。
                data = p.read_bytes()
                if not data.startswith(b"\xef\xbb\xbf"):
                    data = b"\xef\xbb\xbf" + data
                zi = zipfile.ZipInfo(arc, date_time=(2026, 12, 28, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(zi, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            else:
                zf.write(p, arc)
    os.replace(tmp, out)

    h = hashlib.sha256()
    with open(out, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
    print(f"已生成：{out}")
    print(f"版本：{version}  文件数：{len(files)}  大小：{out.stat().st_size / 1048576:.2f} MB")
    print(f"SHA-256：{digest}")
    if not args.no_sha256:
        side = out.with_name(out.name + ".sha256")
        side.write_text(f"{digest}  {out.name}\n", encoding="utf-8")
        print(f"校验文件：{side}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())