"""v1.39 实时声音可疑度（速度优先轻量声学初筛）单元测试。"""
from __future__ import annotations

import unittest

import numpy as np

from core.live_suspicion import (
    FAST_THRESHOLDS,
    FAST_WEIGHTS,
    LIVE_FIRST_SCORE_SAMPLES,
    LIVE_HOP_SAMPLES,
    LIVE_SR,
    LIVE_WINDOW_SAMPLES,
    analyze_live_window,
    live_level,
)


class LiveSuspicionTests(unittest.TestCase):
    def test_timing_constants_match_speed_first_contract(self):
        self.assertEqual(LIVE_SR, 16000)
        self.assertEqual(LIVE_WINDOW_SAMPLES, 12000)      # 0.75 s
        self.assertEqual(LIVE_HOP_SAMPLES, 4000)          # 0.25 s
        self.assertEqual(LIVE_FIRST_SCORE_SAMPLES, 8000)  # 0.5 s
        self.assertAlmostEqual(sum(FAST_WEIGHTS.values()), 1.0, places=6)

    def test_silence_is_inactive_zero(self):
        r = analyze_live_window(np.zeros(LIVE_WINDOW_SAMPLES, dtype=np.float32), LIVE_SR)
        self.assertFalse(r["active"])
        self.assertEqual(r["index"], 0.0)
        self.assertEqual(set(r["components"]), set(FAST_WEIGHTS))
        self.assertIn("features", r)

    def test_pure_harmonic_tone_is_high_suspicion(self):
        t = np.arange(LIVE_WINDOW_SAMPLES) / LIVE_SR
        r = analyze_live_window(0.2 * np.sin(2 * np.pi * 220 * t), LIVE_SR)
        self.assertTrue(r["active"])
        self.assertTrue(r["voiced"])
        self.assertGreater(r["index"], 70.0)
        self.assertGreater(r["components"]["spectral_purity"], 80.0)
        self.assertGreater(r["components"]["periodicity"], 80.0)

    def test_white_noise_is_low_suspicion(self):
        rng = np.random.default_rng(1234)
        r = analyze_live_window(rng.normal(0.0, 0.08, LIVE_WINDOW_SAMPLES), LIVE_SR)
        self.assertTrue(r["active"])
        self.assertLess(r["index"], 20.0)
        self.assertEqual(r["components"]["periodicity"], 0.0)
        self.assertEqual(r["components"]["prosody_regularity"], 0.0)

    def test_non_finite_and_clipping_are_safe(self):
        rng = np.random.default_rng(7)
        x = rng.normal(0.0, 0.1, LIVE_WINDOW_SAMPLES).astype(np.float32)
        x[:50] = np.nan
        x[50:100] = np.inf
        x[100:300] = 5.0
        r = analyze_live_window(x, LIVE_SR)
        self.assertTrue(r["active"])
        self.assertGreaterEqual(r["index"], 0.0)
        self.assertLessEqual(r["index"], 100.0)

    def test_short_and_empty_inputs_are_safe(self):
        self.assertFalse(analyze_live_window(np.zeros(0, dtype=np.float32), LIVE_SR)["active"])
        self.assertFalse(analyze_live_window(np.ones(100, dtype=np.float32) * 0.1, LIVE_SR)["active"])

    def test_resamples_48k_input(self):
        sr = 48000
        t = np.arange(sr) / sr
        x = (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        r = analyze_live_window(x, sr)
        self.assertTrue(r["active"])
        self.assertGreater(r["index"], 70.0)

    def test_thresholds_are_public_and_levels_ordered(self):
        self.assertLess(FAST_THRESHOLDS["jitter_low"], FAST_THRESHOLDS["jitter_high"])
        keys = [live_level(v)[0] for v in (0, 25, 45, 65, 85)]
        self.assertEqual(keys, ["calm", "low", "watch", "elevated", "high"])
        self.assertEqual(live_level(80.0), ("high", "高度可疑"))


if __name__ == "__main__":
    unittest.main()