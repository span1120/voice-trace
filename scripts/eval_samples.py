"""对多个样本比较三个神经模型的输出（不跑声学取证），用于快速核对方向与校准。"""
from __future__ import annotations
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.audio_io import load_audio_bundle  # noqa: E402
from core.config import SR, AASIST4_THRESHOLD, AASIST4_T, SPECTRA_THRESHOLD, SPECTRA_T  # noqa: E402
from core.models import ModelManager, make_window_starts, slice_windows, calibrate_p_fake, sigmoid  # noqa: E402


def main():
    files = [Path(x) for x in sys.argv[1:]]
    mgr = ModelManager()
    for f in files:
        try:
            b = load_audio_bundle(f, max_duration=30)
            a = b["audio16k"]
            starts, _ = make_window_starts(len(a))
            wins = slice_windows(a, starts)
            t0 = time.time()
            la = mgr.score_aasist4(wins)
            ls = mgr.score_spectra(wins)
            pa = mgr.score_ast_spoof(wins)
            pa = np.clip(pa, 1e-4, 1 - 1e-4)
            p_a = calibrate_p_fake(float(np.mean(la)), AASIST4_THRESHOLD, AASIST4_T) * 100
            p_s = calibrate_p_fake(float(np.mean(ls)), SPECTRA_THRESHOLD, SPECTRA_T) * 100
            p_t = sigmoid(float(np.mean(np.log(pa / (1 - pa))))) * 100
            print(f"\n{f.name}  dur={len(a)/SR:.1f}s n={len(starts)} sr={b.get('fullband_sr')} t={time.time()-t0:.1f}s")
            print(f"  AASIST4  p={p_a:6.2f}%  logits={np.round(la,2).tolist()}")
            print(f"  Spectra  p={p_s:6.2f}%  logits={np.round(ls,2).tolist()}")
            print(f"  AST      p={p_t:6.2f}%  probs={np.round(pa,3).tolist()}")
        except Exception as e:  # noqa: BLE001
            import traceback; traceback.print_exc()
            print("ERR", f, e)


if __name__ == "__main__":
    main()