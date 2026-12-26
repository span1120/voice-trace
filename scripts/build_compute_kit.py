#!/usr/bin/env python3
"""构建「声鉴 VoiceTrace 独立算力套件」：不需要主软件界面即可下载模型 + 启动算力节点 API。

产物：
  dist/VoiceTrace-v<版本>-compute-kit/       解压即用的目录
  dist/VoiceTrace-v<版本>-compute-kit.zip    分发给普通用户的压缩包（不含模型权重）
  dist/VoiceTrace-v<版本>-compute-kit.zip.sha256

用法：
  python scripts/build_compute_kit.py
  python scripts/build_compute_kit.py --dist D:\\out
"""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read_version() -> str:
    txt = (ROOT / "core" / "config.py").read_text(encoding="utf-8")
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', txt)
    if not m:
        raise SystemExit("未能从 core/config.py 读取 APP_VERSION")
    return m.group(1)


def copy_file(src: Path, dst: Path, *, crlf: bool = False) -> None:
    if not src.exists():
        raise FileNotFoundError(f"缺少打包文件：{src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    data = src.read_bytes()
    if crlf:
        data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    dst.write_bytes(data)


def build(dist_dir: Path) -> tuple[Path, Path, str]:
    version = read_version()
    name = f"VoiceTrace-v{version}-compute-kit"
    folder = dist_dir / name
    zip_path = dist_dir / f"{name}.zip"
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True, exist_ok=True)

    # 1) 入口与核心算法（不含 app.py / static / models / data）
    copy_file(ROOT / "voice_trace_compute.py", folder / "voice_trace_compute.py")
    for p in sorted((ROOT / "core").glob("*.py")):
        copy_file(p, folder / "core" / p.name)

    # 2) 模型下载脚本与环境安装脚本
    for fn in ("setup_models.py", "fast_download.py", "fetch_rawnet.py", "setup_windows.ps1"):
        copy_file(ROOT / "scripts" / fn, folder / "scripts" / fn)

    # 3) 依赖、许可证与模型说明
    for fn in ("requirements.txt", "LICENSE", "THIRD_PARTY_NOTICES.md", "MODELS.md"):
        copy_file(ROOT / fn, folder / fn)
    extra_docs = ROOT / "docs" / "COMPUTE_NODE.md"
    if extra_docs.exists():
        copy_file(extra_docs, folder / "docs" / "COMPUTE_NODE.md")

    # 4) 算力套件专属：双击脚本与说明
    kit = ROOT / "compute_kit"
    copy_file(kit / "README.md", folder / "README_算力节点.md")
    copy_file(kit / "使用说明.txt", folder / "使用说明.txt")
    for bat in ("仅下载模型.bat", "一键部署算力节点.bat", "启动算力节点.bat"):
        copy_file(kit / bat, folder / bat, crlf=True)

    # 5) 生成 zip（确定性排序；跳过缓存文件）
    files: list[Path] = []
    for p in sorted(folder.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix.lower() not in (".pyc", ".pyo"):
            files.append(p)
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p in files:
            arc = f"{name}/{p.relative_to(folder).as_posix()}"
            zi = zipfile.ZipInfo(arc, date_time=(2026, 12, 26, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, p.read_bytes())
    h = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_path = zip_path.with_name(zip_path.name + ".sha256")
    sha_path.write_text(f"{h}  {zip_path.name}\n", encoding="utf-8")
    return folder, zip_path, h


def main() -> int:
    ap = argparse.ArgumentParser(description="构建 VoiceTrace 独立算力套件目录与 zip")
    ap.add_argument("--dist", default=str(ROOT / "dist"), help="输出目录，默认 dist/")
    args = ap.parse_args()
    dist_dir = Path(args.dist).expanduser().resolve()
    dist_dir.mkdir(parents=True, exist_ok=True)
    folder, zip_path, h = build(dist_dir)
    n_files = sum(1 for p in folder.rglob("*") if p.is_file())
    print(f"[compute-kit] 目录：{folder}  ({n_files} 个文件)")
    print(f"[compute-kit] 压缩包：{zip_path}  ({zip_path.stat().st_size:,} 字节)")
    print(f"[compute-kit] SHA-256：{h}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())