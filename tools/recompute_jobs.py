"""按 job_id 原地重算历史任务：保留 job_id、源文件与目录，只更新分析结果。

用法（先停掉占用 GPU 的 8765 服务再运行，避免显存不足）：
    .venv\\Scripts\\python.exe tools\\recompute_jobs.py b4e9a7c6f26e c25fe483a1d8 ...
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import JOBS_DIR  # noqa: E402
from core.models import ModelManager  # noqa: E402
from core.pipeline import process_file  # noqa: E402


def _noop(_ev: dict) -> None:
    pass


def main() -> int:
    ids = [a.strip() for a in sys.argv[1:] if a.strip()]
    if not ids:
        print("usage: python tools/recompute_jobs.py <job_id> [...]")
        return 2
    manager = ModelManager()
    manager.warmup(["aasist4", "spectra", "audioset", "wavlm_sv"])
    print(f"engine: {manager.device} / {manager.gpu_name}", flush=True)
    for jid in ids:
        jd = JOBS_DIR / jid
        old_p = jd / "result.json"
        if not old_p.exists():
            print(f"[skip] {jid}: result.json not found", flush=True)
            continue
        old = json.loads(old_p.read_text(encoding="utf-8"))
        srcs = [p for p in jd.glob("source.*") if p.is_file()]
        if not srcs:
            print(f"[skip] {jid}: source file not found", flush=True)
            continue
        src = srcs[0]
        content = old.get("content") or {}
        mode = content.get("requested_mode") or ("song" if content.get("content_type") == "song" else "auto")
        filename = old.get("filename") or src.name
        file_size = int(old.get("file_size") or src.stat().st_size)
        t0 = time.time()
        print(f"[run] {jid} {filename} mode={mode} size={file_size}", flush=True)
        try:
            r = process_file(src, jd, filename, mode, manager, emit=_noop, job_id=jid, file_size=file_size)
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            print(f"[fail] {jid}: {type(e).__name__}: {e}", flush=True)
            continue
        sc = r.get("score") or {}
        av = r.get("av_sync") or {}
        p = r.get("pitch") or {}
        vis = r.get("visual") or {}
        line = {
            "job": jid,
            "filename": filename,
            "mode": mode,
            "content": (r.get("content") or {}).get("content_type"),
            "p_ai": sc.get("p_ai"),
            "p_ai_audio_only": sc.get("p_ai_audio_only"),
            "av_score": av.get("score") if av.get("applicable") else None,
            "av_label": av.get("label"),
            "av_delta_logit": av.get("suggested_logit_delta"),
            "av_applied": (sc.get("av_adjustment") or {}).get("applied"),
            "pitch": p.get("score") if p.get("available") else None,
            "visual": vis.get("p_ai") if vis.get("available") else None,
            "verdict": (r.get("verdict") or {}).get("label"),
            "elapsed": round(time.time() - t0, 1),
        }
        print("[done] " + json.dumps(line, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())