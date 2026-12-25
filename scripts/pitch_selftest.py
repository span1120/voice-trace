"""修音检测模块自检：合成「自然嗓音（滑音 + 颤音 + 微抖动）」与「硬修音（半音网格 + 平台 + 阶梯瞬跳）」
两种对照信号，验证 core.pitch 的指标方向与量级。仅用于工程校准，不代表真实歌唱数据集评测。
用法：.venv\\Scripts\\python.exe scripts\\pitch_selftest.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.pitch import analyze_pitch_correction  # noqa: E402

SR = 16000
HOP = 160


def _smooth_noise(n: int, rng: np.random.Generator, win: int = 9) -> np.ndarray:
    x = rng.normal(0.0, 1.0, n)
    k = np.ones(win) / win
    y = np.convolve(x, k, mode="same")
    return y / (np.std(y) + 1e-9)


def synth_voice(mode: str, seed: int = 7, note_dur: float = 0.56, n_notes: int = 16) -> np.ndarray:
    """mode = 'natural' | 'tuned'。返回 16 kHz 单声道 float32。"""
    rng = np.random.default_rng(seed)
    # 简单旋律：级进 + 跳进，覆盖约一个八度
    degrees = [0, 2, 4, 5, 7, 5, 4, 2, 0, 4, 7, 9, 7, 5, 4, 2]
    base_midi = 57  # A3 = 220 Hz
    notes = [(base_midi + d, note_dur) for d in degrees[:n_notes]]
    total = sum(d for _, d in notes)
    n = int(total * SR)
    t = np.arange(n) / SR
    # 每个采样点所在音符
    bounds = np.cumsum([0.0] + [d for _, d in notes])
    idx = np.clip(np.searchsorted(bounds, t, side="right") - 1, 0, len(notes) - 1)
    midi_target = np.array([m for m, _ in notes], dtype=np.float64)[idx]
    t_in_note = t - bounds[idx]
    dur_note = np.array([d for _, d in notes])[idx]

    if mode == "natural":
        # 1) 音符间 110 ms 连续滑音（音高平滑过渡，而非阶梯）：直接覆盖过渡窗内的 midi 轨迹
        midi = midi_target.copy()
        glide_len = int(0.11 * SR)
        for k in range(1, len(notes)):
            c = int(bounds[k] * SR)
            a, b = notes[k - 1][0], notes[k][0]
            lo, hi = max(0, c - glide_len // 2), min(n, c + glide_len // 2)
            u = (np.arange(lo, hi) - (c - glide_len // 2)) / max(1, glide_len)
            u = 0.5 - 0.5 * np.cos(np.pi * np.clip(u, 0, 1))
            midi[lo:hi] = a + (b - a) * u
        # 2) 自然颤音：起音 ~140 ms 后出现，5.6 Hz，±34 音分，带轻微速率/深度漂移
        vib_depth = 0.34 * np.clip((t_in_note - 0.14) / 0.18, 0.0, 1.0) * np.clip((dur_note - t_in_note) / 0.08, 0, 1)
        rate = 5.6 + 0.25 * np.sin(2 * np.pi * 0.31 * t + 0.4)
        vib_phase = 2 * np.pi * np.cumsum(rate) / SR + rng.uniform(0, 2 * np.pi)
        midi += vib_depth * np.sin(vib_phase)
        # 3) 起音滑音（scoop）+ 细微抖动/漂移（约 7–9 音分）
        midi += -0.18 * np.exp(-t_in_note / 0.055)
        midi += 0.085 * _smooth_noise(n, rng, win=11)
        midi += 0.05 * np.sin(2 * np.pi * 0.43 * t + 1.1)
    elif mode == "tuned":
        # 硬修音：目标半音网格（带 ±1.2 音分/帧的量化残差抖动），无滑音、无颤音，音符切换为瞬时阶梯
        midi = np.round(midi_target) + rng.normal(0.0, 0.012, n)
    else:
        raise ValueError(mode)

    f0 = 440.0 * 2 ** ((midi - 69.0) / 12.0)
    phase = 2 * np.pi * np.cumsum(f0) / SR
    # 谐波叠加（近似人声，带固定共振峰包络）
    sig = np.zeros(n)
    for k in range(1, 16):
        fk = f0 * k
        amp = (1.0 / k ** 1.15) * np.exp(-((fk - 650.0) / 520.0) ** 2) * 1.6 + 0.12 / k
        sig += amp * np.sin(k * phase + rng.uniform(0, 2 * np.pi))
    # 轻微气声
    sig += 0.012 * rng.normal(0.0, 1.0, n)
    # 起止淡入淡出
    fade = int(0.02 * SR)
    sig[:fade] *= np.linspace(0, 1, fade)
    sig[-fade:] *= np.linspace(1, 0, fade)
    sig = sig / (np.max(np.abs(sig)) + 1e-9) * 0.5
    return sig.astype(np.float32)


def main():
    for mode in ("natural", "tuned"):
        y = synth_voice(mode)
        t0 = time.time()
        r = analyze_pitch_correction(y, SR, content_type="song", source="selftest")
        dt = time.time() - t0
        if not r.get("available"):
            print(f"[{mode}] UNAVAILABLE: {r.get('reason')}")
            continue
        m = r["metrics"]
        print(f"\n=== {mode} ===  score={r['score']} verdict={r['verdict']} ({r['label']}) conf={r['confidence']} tracker={r['tracker']} {dt:.2f}s")
        print(f"  voiced={m['voiced_seconds']}s ratio={m['voiced_ratio']} f0={m['f0_median_hz']} range={m['pitch_range_semitones']}st")
        print(f"  frac10={m['frac_within_10c']} std={m['residual_std_cents']}c R={m['circular_R']} off={m['pitch_offset_cents']}c")
        print(f"  flat={m['flat_fraction']} longest={m['longest_flat_ms']}ms plats={m['plateau_notes']} trans={m['plateau_transitions']} snaps={m['snap_events_count']} snap_ratio={m['snap_ratio']}")
        print(f"  sustained={m['sustained_notes']} vib={m['vibrato_notes']} vib_ratio={m['vibrato_ratio']} detrend_std={m['detrended_pitch_std_cents']}c")
        print("  components:", [(c['key'], c['score'], c['max']) for c in r["components"]])
        for e in r["explanation"]["for_corrected"][:2]:
            print("  FOR:", e["title"], "|", e["detail"][:110])


if __name__ == "__main__":
    main()