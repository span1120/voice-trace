"""下载 SOFIA 所需 RawNet2 权重 epoch_49.pth（仅当缺失或不完整时，多源断点续传）。

直接运行本脚本亦可；`setup_models.py` 默认会先尝试发行版引导资源包，
资源包不可用时自动回退到这里使用的多 URL 下载。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fast_download as fd  # noqa: E402

TOTAL = 70531737
OUT = ROOT / "models" / "SOFIA" / "epoch_49.pth"
URLS = [
    "https://raw.githubusercontent.com/homura23/SOFIA/main/third_party/rawnet/epoch_49.pth",
    "https://cdn.jsdelivr.net/gh/homura23/SOFIA@main/third_party/rawnet/epoch_49.pth",
    "https://raw.gitmirror.com/homura23/SOFIA/main/third_party/rawnet/epoch_49.pth",
    "https://gitee.com/span98/voice-trace/releases/download/v1.41.0/VoiceTrace-Bootstrap-Assets.zip",
]
BOOTSTRAP_ZIP = URLS[-1]
RAW_URLS = URLS[:-1]


def _from_bootstrap() -> bool:
    """从发行版引导资源包中解出 epoch_49.pth。"""
    import zipfile

    cache = ROOT / ".cache" / "bootstrap_assets"
    cache.mkdir(parents=True, exist_ok=True)
    zip_path = cache / "VoiceTrace-Bootstrap-Assets.zip"
    try:
        fd.fetch_url(BOOTSTRAP_ZIP, zip_path, min_size=50_000_000, max_rounds=2)
        with zipfile.ZipFile(zip_path, "r") as zf:
            members = [n for n in zf.namelist() if n.replace("\\", "/").endswith("/models/SOFIA/epoch_49.pth")]
            if not members:
                return False
            OUT.parent.mkdir(parents=True, exist_ok=True)
            tmp = OUT.with_name(OUT.name + ".tmp")
            with zf.open(members[0], "r") as src, open(tmp, "wb") as out:
                while True:
                    buf = src.read(1024 * 1024)
                    if not buf:
                        break
                    out.write(buf)
            if tmp.stat().st_size != TOTAL:
                tmp.unlink(missing_ok=True)
                return False
            tmp.replace(OUT)
            return True
    except Exception:
        return False


def main() -> int:
    if OUT.exists() and OUT.stat().st_size == TOTAL:
        print("already complete", flush=True)
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.unlink(missing_ok=True)
    if _from_bootstrap() and OUT.exists() and OUT.stat().st_size == TOTAL:
        print(f"complete size={OUT.stat().st_size} (bootstrap)", flush=True)
        return 0
    try:
        fd.fetch_url(RAW_URLS, OUT, expected_size=TOTAL, min_size=TOTAL - 64, max_rounds=3)
    except Exception as e:  # noqa: BLE001
        print(f"FAILED: {e}", flush=True)
        return 1
    ok = OUT.exists() and OUT.stat().st_size == TOTAL
    print(f"complete size={OUT.stat().st_size if OUT.exists() else 0} ok={ok}", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())