"""对本地样本跑完整检测流水线并打印摘要。"""
from __future__ import annotations
import json
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from core.models import ModelManager  # noqa: E402
from core.pipeline import process_file  # noqa: E402


def main():
    args = sys.argv[1:]
    src = Path(args[0])
    mode = args[1] if len(args) > 1 else "auto"
    outdir = Path(args[2]) if len(args) > 2 else (ROOT / "data" / "jobs" / f"test_{int(time.time())}")
    mgr = ModelManager()
    ev_types = {}

    def emit(ev):
        ev_types[ev.get("type")] = ev_types.get(ev.get("type"), 0) + 1
        if ev.get("type") in ("model_done", "model_error", "content", "error"):
            print("  EVENT", ev.get("type"), ev.get("model") or ev.get("content_type") or "", ev.get("p_fake_pct", ""), ev.get("message", ""), flush=True)

    print(f"=== process_file {src.name} mode={mode} -> {outdir}", flush=True)
    t0 = time.time()
    try:
        r = process_file(src, outdir, src.name, mode, mgr, emit=emit, job_id=outdir.name, file_size=src.stat().st_size)
    except Exception:
        traceback.print_exc()
        print("PIPELINE FAILED", flush=True)
        return
    print(f"=== DONE in {time.time()-t0:.1f}s", flush=True)
    print("verdict:", json.dumps(r["verdict"], ensure_ascii=False))
    print("score:", json.dumps({k: r["score"][k] for k in ("p_ai", "model_spread_pct", "confidence", "partial", "peak_p", "low_p", "weights")}, ensure_ascii=False))
    print("content:", json.dumps({k: r["content"].get(k) for k in ("content_type", "type_label", "used_vocals", "sofia_available", "route_note")}, ensure_ascii=False))
    print("audioset:", json.dumps(r["content"].get("audioset", {}), ensure_ascii=False)[:500])
    for m in r["models"]:
        print(f"  MODEL {m['key']:10s} p={m['p_fake_pct']:.2f}% mean={m['score_mean']} thr={m['threshold']} win=[{m['window_min']},{m['window_max']}] n={m['n_windows']} t={m['seconds']}s")
    print("dimensions:")
    for d in r["dimensions"]:
        print(f"  DIM {d['id']:20s} level={d['level']:7s} score={d['ai_score']} | {d.get('headline')} | metrics={[(m['label'], m['value']) for m in d.get('metrics', [])][:5]}")
    print("model_errors:", r.get("model_errors"))
    print("elapsed:", r.get("elapsed_seconds"), "spectrogram_ok:", r.get("spectrogram_ok"))
    print("why_title:", r["explanations"].get("why_title"))
    print("summary:", r["explanations"].get("summary"))
    print("for_ai:", [(x["title"]) for x in r["explanations"].get("for_ai", [])])
    print("for_real:", [(x["title"]) for x in r["explanations"].get("for_real", [])])
    print("limitations:", r["explanations"].get("limitations"))
    print("OUTDIR", outdir)


if __name__ == "__main__":
    main()