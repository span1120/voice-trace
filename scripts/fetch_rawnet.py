"""并发分段下载 SOFIA 的 RawNet2 预训练权重 epoch_49.pth（仅当文件缺失或不完整时）。"""
from __future__ import annotations

import concurrent.futures as cf
import os
import sys
import time
import urllib.request
from pathlib import Path

URL = "https://raw.githubusercontent.com/homura23/SOFIA/main/third_party/rawnet/epoch_49.pth"
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "models" / "SOFIA" / "epoch_49.pth"
TOTAL = 70531737
THREADS = 8


def fetch_range(i: int, start: int, end: int) -> int:
    part = OUT.with_suffix(f".part{i}")
    want = end - start + 1
    for attempt in range(5):
        try:
            if part.exists() and part.stat().st_size == want:
                return want
            req = urllib.request.Request(URL, headers={"Range": f"bytes={start}-{end}", "User-Agent": "curl/8.0"})
            with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
                while True:
                    buf = r.read(256 * 1024)
                    if not buf:
                        break
                    f.write(buf)
            if part.stat().st_size == want:
                return want
        except Exception as e:  # noqa: BLE001
            print(f"chunk {i} attempt {attempt + 1} failed: {e}", flush=True)
            time.sleep(2)
    raise RuntimeError(f"chunk {i} failed after retries")


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if OUT.exists() and OUT.stat().st_size == TOTAL:
        print("already complete", flush=True)
        return 0
    # 清理不完整文件，避免与旧下载混淆
    for p in OUT.parent.glob("epoch_49.p*"):
        p.unlink(missing_ok=True)
    chunk = (TOTAL + THREADS - 1) // THREADS
    ranges = [(i, i * chunk, min(TOTAL - 1, (i + 1) * chunk - 1)) for i in range(THREADS)]
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=THREADS) as ex:
        futs = [ex.submit(fetch_range, *r) for r in ranges]
        for fut in cf.as_completed(futs):
            print(f"done {fut.result()} bytes in {time.time()-t0:.0f}s", flush=True)
    with open(OUT, "wb") as out:
        for i, _, _ in ranges:
            part = OUT.with_suffix(f".part{i}")
            with open(part, "rb") as f:
                while True:
                    buf = f.read(1024 * 1024)
                    if not buf:
                        break
                    out.write(buf)
            part.unlink(missing_ok=True)
    print(f"complete size={OUT.stat().st_size} elapsed={time.time()-t0:.0f}s", flush=True)
    return 0 if OUT.stat().st_size == TOTAL else 1


if __name__ == "__main__":
    sys.exit(main())