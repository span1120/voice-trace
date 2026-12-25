"""快速冒烟测试：逐个加载新模型并做一次 GPU 推理。"""
from __future__ import annotations
import sys
import time
import traceback
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.models import ModelManager  # noqa: E402
from core.config import SR, WIN_SAMPLES  # noqa: E402


def main():
    keys = sys.argv[1:] or ["spectra", "ast_spoof", "audioset"]
    mgr = ModelManager()
    rng = np.random.default_rng(0)
    t = np.arange(WIN_SAMPLES, dtype=np.float32) / SR
    # 带包络的谐波信号 + 少量噪声，避免纯正弦
    sig = (0.22 * np.sin(2 * np.pi * 180 * t) + 0.08 * np.sin(2 * np.pi * 360 * t)
           + 0.03 * np.sin(2 * np.pi * 540 * t) + 0.008 * rng.standard_normal(WIN_SAMPLES)).astype(np.float32)
    windows = np.stack([sig, sig * 0.8])
    for key in keys:
        print(f"\n=== {key} ===", flush=True)
        t0 = time.time()
        try:
            ok = mgr.available(key)
            print(f"available={ok} load={time.time()-t0:.2f}s err={mgr.errors.get(key)}", flush=True)
            if not ok:
                continue
            t1 = time.time()
            if key == "spectra":
                out = mgr.score_spectra(windows, batch_size=2)
                print("spectra logits:", out, f"infer={time.time()-t1:.2f}s", flush=True)
            elif key == "ast_spoof":
                out = mgr.score_ast_spoof(windows, batch_size=2)
                print("ast_spoof p:", out, f"infer={time.time()-t1:.2f}s", flush=True)
                bundle = mgr._cache["ast_spoof"]
                print("id2label:", bundle["id2label"], "spoof_idx:", bundle["spoof_idx"], flush=True)
            elif key == "audioset":
                out = mgr.tag_audioset(sig)
                print("audioset:", {k: out[k] for k in ("content_type", "singing", "music", "speech")}, flush=True)
                print("top:", out["top_tags"][:6], flush=True)
            elif key == "wavlm_sv":
                segs = np.stack([sig[: 2 * SR], sig[: 2 * SR] * 0.9])
                emb = mgr.embed_speaker(segs)
                print("embed:", emb.shape, "norm:", np.linalg.norm(emb, axis=1), flush=True)
            if key == "aasist4":
                out = mgr.score_aasist4(windows, batch_size=2)
                print("aasist4 logits:", out, f"infer={time.time()-t1:.2f}s", flush=True)
            print("vram:", mgr.vram_info(), flush=True)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            print("FAILED:", type(e).__name__, e, flush=True)


if __name__ == "__main__":
    main()