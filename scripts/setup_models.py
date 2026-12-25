"""下载声鉴 VoiceTrace 所需全部模型权重与模型源码（幂等，可重复运行）。

用法：
    .venv\\Scripts\\python.exe scripts\\setup_models.py            # 下载缺失文件
    .venv\\Scripts\\python.exe scripts\\setup_models.py --check    # 只检查本机是否就绪
    .venv\\Scripts\\python.exe scripts\\setup_models.py mediapipe  # 只处理指定分组（core/extra/vision/music/sofia/mediapipe）

说明：
- 模型权重不随本仓库分发，全部从各自上游下载；请遵守 THIRD_PARTY_NOTICES.md 中的许可限制。
- 国内网络可通过环境变量 HF_ENDPOINT 切换 Hugging Face 镜像（默认 https://hf-mirror.com）。
- SOFIA 源码/权重默认从 GitHub raw 下载；如访问困难，可设置环境变量 SOFIA_RAW_BASE 为可用镜像前缀。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"
sys.path.insert(0, str(ROOT / "scripts"))

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "120")

SOFIA_RAW_BASE = os.environ.get("SOFIA_RAW_BASE", "https://raw.githubusercontent.com/homura23/SOFIA/main").rstrip("/")
SOFIA_FILES = [
    ("third_party/rawnet/model.py", "models/SOFIA/model.py", 8141),
    ("third_party/rawnet/model_config_RawNet.yaml", "models/SOFIA/model_config_RawNet.yaml", 343),
    ("checkpoint/sofia_V1_rawnet/sofia_V1_rawnet.pt", "models/SOFIA/sofia_rawnet.pt", 6343746),
]
MEDIAPIPE_FILE = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
    "models/mediapipe/face_landmarker.task",
    3758596,
)


def _size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def _looks_complete(path: Path, min_size: int = 1024) -> bool:
    return path.exists() and path.stat().st_size >= min_size


def _download(url: str, dest: Path, min_size: int = 1024, timeout: int = 120) -> None:
    if _looks_complete(dest, min_size):
        print(f"SKIP {dest.relative_to(ROOT)} ({_size(dest) / 1048576:.1f} MB)")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    print(f"GET  {url}\n  -> {dest.relative_to(ROOT)}", flush=True)
    t0 = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": "VoiceTrace-setup/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
        while True:
            buf = r.read(1024 * 256)
            if not buf:
                break
            f.write(buf)
    if tmp.stat().st_size < min_size:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"下载不完整：{url}")
    os.replace(tmp, dest)
    print(f"OK   {dest.relative_to(ROOT)} ({dest.stat().st_size / 1048576:.1f} MB, {time.time() - t0:.1f}s)", flush=True)


def hf_models(check_only: bool, groups: list[str]) -> list[str]:
    """复用 fast_download 的镜像与多线程分段下载器下载 core/extra/vision 组。"""
    import fast_download as fd  # noqa: PLC0415

    missing: list[str] = []
    for group in groups:
        if group not in fd.GROUPS:
            continue
        for repo, rel_dir, files in fd.GROUPS[group]:
            for fn in files:
                dest = ROOT / rel_dir / fn
                if _looks_complete(dest, min_size=1):
                    continue
                rel = f"{rel_dir}/{fn}"
                missing.append(rel)
                if check_only:
                    continue
                try:
                    fd.fetch(repo, rel_dir, fn)
                except Exception as e:  # noqa: BLE001
                    print(f"FAIL {repo}/{fn}: {type(e).__name__}: {e}", flush=True)
    return missing


def sofia(check_only: bool) -> list[str]:
    missing: list[str] = []
    if "sofia" not in SELECTED:
        return missing
    for src_rel, dst_rel, expected in SOFIA_FILES:
        dest = ROOT / dst_rel
        if dest.exists() and dest.stat().st_size == expected:
            print(f"SKIP {dst_rel} ({expected / 1048576:.1f} MB)")
            continue
        missing.append(dst_rel)
        if check_only:
            continue
        try:
            _download(f"{SOFIA_RAW_BASE}/{src_rel}", dest, min_size=max(64, expected - 64))
            if dest.stat().st_size != expected:
                print(f"WARN {dst_rel} 大小 {dest.stat().st_size} != 期望 {expected}", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"FAIL {dst_rel}: {type(e).__name__}: {e}", flush=True)
    raw_net = ROOT / "models" / "SOFIA" / "epoch_49.pth"
    if raw_net.exists() and raw_net.stat().st_size == 70531737:
        print("SKIP models/SOFIA/epoch_49.pth (67.3 MB)")
    else:
        missing.append("models/SOFIA/epoch_49.pth")
        if not check_only:
            print("RUN  scripts/fetch_rawnet.py（下载 SOFIA 所需 RawNet2 epoch_49.pth，约 67 MB）", flush=True)
            subprocess.run([sys.executable, str(ROOT / "scripts" / "fetch_rawnet.py")], check=False)
    return missing


def mediapipe(check_only: bool) -> list[str]:
    if "mediapipe" not in SELECTED:
        return []
    url, dst_rel, expected = MEDIAPIPE_FILE
    dest = ROOT / dst_rel
    if dest.exists() and dest.stat().st_size == expected:
        print(f"SKIP {dst_rel} ({expected / 1048576:.1f} MB)")
        return []
    if check_only:
        return [dst_rel]
    try:
        _download(url, dest, min_size=expected - 64)
    except Exception as e:  # noqa: BLE001
        print(f"FAIL {dst_rel}: {type(e).__name__}: {e}", flush=True)
    return []


ALL_GROUPS = ["core", "extra", "vision", "music", "sofia", "mediapipe"]
SELECTED: list[str] = ALL_GROUPS


def main() -> int:
    global SELECTED
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    check_only = "--check" in sys.argv[1:]
    SELECTED = args or ALL_GROUPS

    missing: list[str] = []
    missing += hf_models(check_only, [g for g in SELECTED if g in ("core", "extra", "vision", "music")])
    missing += sofia(check_only)
    missing += mediapipe(check_only)

    missing = sorted(set(missing))
    print("\n=== 模型就绪检查 ===", flush=True)
    if missing:
        print(f"仍缺少 {len(missing)} 个文件：", flush=True)
        for m in missing:
            print("  - " + m, flush=True)
        return 1
    print("全部模型文件就绪。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())