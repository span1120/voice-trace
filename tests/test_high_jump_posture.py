"""高跳跃音/快字—口型响应速度与微颤旁证测试（v1.26）。"""
from __future__ import annotations

import unittest

import numpy as np

from core.high_jump_posture import (
    HIGH_JUMP_POSTURE_THRESHOLDS,
    analyze_high_jump_posture,
    high_jump_posture_unavailable,
)


def _case(mode: str = "natural", seconds: float = 12.0) -> dict:
    fps = 15.0
    afps = 100.0
    n_f = int(fps * seconds)
    n_a = int(afps * seconds)
    t_g = np.arange(n_f) / fps
    t_a = np.arange(n_a) / afps
    jumps = [1.0, 3.0, 5.0, 7.0, 9.0]
    midi = np.full(n_a, 60.0)
    for j in jumps:
        high = (t_a >= j) & (t_a < j + 0.85)
        midi[high] = 66.0
        # 高音段加 5.5 Hz、约 ±0.35 半音的音高颤音调制
        midi[high] += 0.35 * np.sin(2 * np.pi * 5.5 * (t_a[high] - j))
    db = 18.0 + 0.8 * np.sin(2 * np.pi * 5.5 * t_a)
    A = {
        "t": t_a, "midi": midi, "voiced": np.ones(n_a, dtype=bool), "db": db,
        "noise_floor_db": -48.0,
    }
    # 画面口颌基线
    gap = np.full(n_f, 0.060)
    iaper = np.full(n_f, 0.025)
    jaw = np.full(n_f, 0.30)
    if mode == "natural":
        for j in jumps:
            dt = t_g - j
            bump = np.exp(-((dt - 0.12) / 0.09) ** 2)
            gap += 0.045 * bump
            iaper += 0.020 * bump
            jaw += 0.11 * bump
        # 高音段可见 5.5 Hz 口颌微颤
        high_mask = np.zeros(n_f, dtype=bool)
        for j in jumps:
            high_mask |= (t_g >= j + 0.15) & (t_g <= j + 0.80)
        gap += np.where(high_mask, 0.010 * np.sin(2 * np.pi * 5.5 * t_g), 0.0)
    else:
        rng = np.random.default_rng(3)
        gap += rng.normal(0, 4e-4, n_f)   # 低于测量底限的噪声
        iaper += rng.normal(0, 1.5e-4, n_f)
        jaw += rng.normal(0, 6e-4, n_f)
    return {"t_grid": t_g, "fps": fps, "gap": gap, "iaper": iaper, "jawopen": jaw, "A": A,
            "audio_source": "vocals", "duration_s": seconds, "jumps": jumps}


class TestHighJumpPosture(unittest.TestCase):
    def test_natural_mouth_response_and_tremor_pass(self):
        c = _case("natural")
        r = analyze_high_jump_posture(c["t_grid"], c["fps"], c["gap"], c["iaper"], c["jawopen"], c["A"],
                                      audio_source="vocals", duration_s=c["duration_s"])
        self.assertTrue(r["available"] and r["applicable"], r)
        self.assertGreaterEqual(r["metrics"]["jump_assessable"], 4, r["metrics"])
        self.assertEqual(r["metrics"]["jump_failed"], 0, r["events"])
        self.assertIn(r["verdict"], ("natural", "normal"), r["verdict"])
        self.assertLess(r["score"], 50.0)
        self.assertTrue(r["explanations"]["for_real"] or r["verdict"] == "normal")

    def test_flat_mouth_fails_jumps_and_micro_tremor(self):
        c = _case("flat")
        r = analyze_high_jump_posture(c["t_grid"], c["fps"], c["gap"], c["iaper"], c["jawopen"], c["A"],
                                      audio_source="vocals", duration_s=c["duration_s"])
        self.assertTrue(r["available"] and r["applicable"], r)
        self.assertGreaterEqual(r["metrics"]["jump_assessable"], 4, r["metrics"])
        self.assertGreaterEqual(r["metrics"]["jump_failed"], 4, r["events"])
        self.assertGreaterEqual(r["metrics"]["micro_tremor_failed"], 3, r["metrics"])
        self.assertIn(r["verdict"], ("suspicious", "weak"), r)
        self.assertGreaterEqual(r["score"], HIGH_JUMP_POSTURE_THRESHOLDS["strong_score"])
        self.assertTrue(r["mismatch_events"])
        self.assertTrue(all(e.get("time_range") for e in r["mismatch_events"]))
        self.assertTrue(r["explanations"]["for_ai"])

    def test_insufficient_events_not_applicable(self):
        seconds = 6.0
        fps = 15.0
        afps = 100.0
        n_f, n_a = int(fps * seconds), int(afps * seconds)
        t_a = np.arange(n_a) / afps
        A = {"t": t_a, "midi": np.full(n_a, 60.0), "voiced": np.ones(n_a, dtype=bool),
             "db": np.full(n_a, 18.0), "noise_floor_db": -48.0}
        t_g = np.arange(n_f) / fps
        r = analyze_high_jump_posture(t_g, fps, np.full(n_f, 0.06), np.full(n_f, 0.02), np.full(n_f, 0.3), A)
        self.assertFalse(r["available"] or r["verdict"] != "not_applicable")
        self.assertEqual(r["verdict"], "not_applicable")
        u = high_jump_posture_unavailable("测试")
        self.assertFalse(u["available"])


if __name__ == "__main__":
    unittest.main()