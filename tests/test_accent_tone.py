"""口音—语气拟态一致性旁证单元测试。"""
from __future__ import annotations

import unittest

import numpy as np

from core.accent_tone import (
    ACCENT_TONE_THRESHOLDS,
    ACCENT_TONE_VERSION,
    accent_tone_unavailable,
    analyze_accent_tone,
)

SR = 16000


def _synth_vowel(dur, *, f0_fn, amp_db_fn, formant_fn=None, bursts=(), seed=0):
    """合成带固定/时变共振峰包络的谐波“元音”；可选高频辅音噪声簇。

    - formant_fn=None：固定 F1/F2，没有咬字/构音变化，用于模拟「平滑人声轨 + 腔调滤镜」。
    - formant_fn 给定时变 F1/F2：模拟真实换字/咬字构音；bursts 模拟辅音起音。
    """
    n = int(dur * SR)
    t = np.arange(n, dtype=float) / SR
    f0 = np.asarray(f0_fn(t), dtype=float)
    phase = 2.0 * np.pi * np.cumsum(f0) / SR
    y = np.zeros(n, dtype=float)
    rng = np.random.default_rng(seed)
    for h in range(1, 25):
        fh = h * f0
        if formant_fn is None:
            f1, f2 = 700.0, 1200.0
        else:
            f1, f2 = formant_fn(t)
        g = 1.0 / (1.0 + ((fh - f1) / 140.0) ** 2) + 0.7 / (1.0 + ((fh - f2) / 220.0) ** 2) + 0.15
        amp = np.where(fh < 7500.0, g / np.sqrt(h), 0.0)
        y += amp * np.sin(h * phase + 0.37 * h)
    y /= max(1e-9, float(np.max(np.abs(y))))
    y *= 10.0 ** (np.asarray(amp_db_fn(t), dtype=float) / 20.0)
    y /= max(1e-9, float(np.max(np.abs(y)))) * 1.7
    for c in bursts:
        w = int(0.035 * SR)
        i0 = int(c * SR)
        if 0 <= i0 < n - w:
            hf = rng.standard_normal(w)
            hf = np.convolve(hf, [1.0, -0.95], mode="same")
            y[i0:i0 + w] += 0.08 * hf / max(1e-9, float(np.std(hf))) * np.hanning(w)
    return np.clip(y, -1.0, 1.0).astype(np.float32)


def _surface_prosody_audio(dur=14.0):
    """只有音高/响度大幅起伏，固定共振峰、无辅音爆发：模拟表层口音/语气滤镜。"""
    return _synth_vowel(
        dur,
        f0_fn=lambda t: 220.0 * 2.0 ** ((5.5 * np.sin(2.0 * np.pi * 0.85 * t) + 1.2 * np.sin(2.0 * np.pi * 0.19 * t)) / 12.0),
        amp_db_fn=lambda t: 8.5 * np.sin(2.0 * np.pi * 1.0 * t - 0.4),
    )


def _effort_only_audio(dur=12.0):
    """只有音量大幅起伏，音高与共振峰不变：模拟后级音量包络演语气。"""
    return _synth_vowel(
        dur,
        f0_fn=lambda t: 220.0 + 0.0 * t,
        amp_db_fn=lambda t: 6.5 * np.sin(2.0 * np.pi * 1.1 * t),
    )


def _natural_audio(dur=14.0):
    """音高/响度起伏同时伴随共振峰移动与辅音起音：模拟正常有咬字的演唱模式。"""
    return _synth_vowel(
        dur,
        f0_fn=lambda t: 220.0 * 2.0 ** ((4.5 * np.sin(2.0 * np.pi * 0.55 * t)) / 12.0),
        amp_db_fn=lambda t: 6.5 * np.sin(2.0 * np.pi * 0.8 * t),
        formant_fn=lambda t: (600.0 + 300.0 * np.sin(2.0 * np.pi * 2.4 * t), 1400.0 + 700.0 * np.sin(2.0 * np.pi * 1.9 * t + 0.8)),
        bursts=[0.2 + 0.22 * i for i in range(60)],
    )


def _steady_audio(dur=8.0):
    return _synth_vowel(dur, f0_fn=lambda t: 220.0 + 0.0 * t, amp_db_fn=lambda t: 0.0 * t)


class TestAccentTone(unittest.TestCase):
    def test_version_and_thresholds_exposed(self):
        self.assertEqual(ACCENT_TONE_VERSION, 1)
        self.assertEqual(ACCENT_TONE_THRESHOLDS["prosody_articulation_weight"], 0.60)
        self.assertEqual(ACCENT_TONE_THRESHOLDS["prosody_effort_weight"], 0.40)
        self.assertEqual(ACCENT_TONE_THRESHOLDS["high_prosody"], 0.70)
        self.assertEqual(ACCENT_TONE_THRESHOLDS["low_articulation"], 0.35)
        self.assertLess(ACCENT_TONE_THRESHOLDS["weak_score"], ACCENT_TONE_THRESHOLDS["strong_score"])

    def test_unavailable_helper_shape(self):
        r = accent_tone_unavailable("测试不可用")
        self.assertFalse(r["available"])
        self.assertFalse(r["applicable"])
        self.assertIsNone(r["score"])
        self.assertEqual(r["verdict"], "unavailable")
        self.assertTrue(r["explanations"]["caveats"])

    def test_short_audio_not_applicable(self):
        r = analyze_accent_tone(_steady_audio(1.5), SR)
        self.assertTrue(r["available"])
        self.assertFalse(r["applicable"])
        self.assertIsNone(r["score"])

    def test_steady_tone_not_applicable(self):
        r = analyze_accent_tone(_steady_audio(8.0), SR)
        self.assertTrue(r["available"])
        self.assertFalse(r["applicable"])
        self.assertEqual(r["verdict"], "not_applicable")
        self.assertIsNone(r["score"])

    def test_surface_prosody_only_triggers_prosody_articulation(self):
        r = analyze_accent_tone(_surface_prosody_audio(), SR, source="vocals")
        self.assertTrue(r["applicable"])
        self.assertIn(r["verdict"], ("suspicious", "weak"))
        self.assertGreaterEqual(r["score"], ACCENT_TONE_THRESHOLDS["weak_score"])
        m = r["metrics"]
        self.assertGreaterEqual(m["decoupled_seconds"], ACCENT_TONE_THRESHOLDS["dec_weak_s"])
        self.assertLess(m["articulation_median"], 0.50)
        self.assertGreater(m["prosody_p90"], 0.60)
        self.assertTrue(any(e["type"] == "prosody_articulation_decoupling" for e in r["events"]))
        self.assertTrue(any(x.get("key") == "prosody_articulation_decoupling" for x in r["explanations"]["for_ai"]))
        for item in r["explanations"]["for_ai"]:
            self.assertTrue(item.get("time_ranges"))
        # 同一音频也满足高动态响度—音色脱耦，但主因应是韵律—构音
        self.assertIsNotNone(m["component_scores"]["prosody_articulation"])
        self.assertLessEqual(0.0, r["score_raw"])
        self.assertLessEqual(r["score"], 100.0)

    def test_loudness_only_triggers_effort_coupling(self):
        r = analyze_accent_tone(_effort_only_audio(), SR, source="vocals")
        self.assertTrue(r["applicable"])
        self.assertIn(r["verdict"], ("suspicious", "weak"))
        self.assertGreaterEqual(r["score"], ACCENT_TONE_THRESHOLDS["weak_score"])
        m = r["metrics"]
        self.assertGreaterEqual(m["effort_decoupled_seconds"], ACCENT_TONE_THRESHOLDS["eff_weak_s"])
        self.assertGreaterEqual(m["high_dynamic_seconds"], 2.0)
        self.assertTrue(m["single_layer"])  # 无显著音高起伏 → 仅响度—发动力度层可用
        self.assertGreaterEqual(r["score_raw"], 60.0)
        self.assertTrue(any(e["type"] == "effort_timbre_decoupling" for e in r["events"]))
        self.assertTrue(any(x.get("key") == "effort_timbre_decoupling" for x in r["explanations"]["for_ai"]))
        for item in r["explanations"]["for_ai"]:
            self.assertTrue(item.get("time_ranges"))
            for a, b in item["time_ranges"]:
                self.assertGreaterEqual(a, 0.0)
                self.assertLessEqual(b, 60.0)
                self.assertLess(a, b)

    def test_natural_articulated_performance_not_suspicious(self):
        r = analyze_accent_tone(_natural_audio(), SR, source="vocals")
        self.assertTrue(r["applicable"])
        self.assertIn(r["verdict"], ("natural", "normal"))
        self.assertLess(r["score"], ACCENT_TONE_THRESHOLDS["weak_score"])
        m = r["metrics"]
        self.assertGreater(m["articulation_median"], 0.65)
        self.assertLess(m["decoupled_seconds"], ACCENT_TONE_THRESHOLDS["dec_weak_s"])
        self.assertLess(m["effort_decoupled_seconds"], ACCENT_TONE_THRESHOLDS["eff_weak_s"])
        self.assertFalse(r["explanations"]["for_ai"])

    def test_structure_components_cards_caveats(self):
        r = analyze_accent_tone(_surface_prosody_audio(), SR, source="mix")
        self.assertTrue(r["components"])
        self.assertTrue(r["metrics_cards"])
        self.assertGreaterEqual(len(r["metrics_cards"]), 4)
        self.assertTrue(r["explanations"]["caveats"])
        joined = " ".join(r["explanations"]["caveats"])
        self.assertIn("不识别口音", joined)
        self.assertIn("不改写", joined)
        self.assertIn("不改", r["summary"])
        for c in r["components"]:
            self.assertIn("key", c)
            self.assertIn("weight", c)
            self.assertGreaterEqual(c["score"], 0.0)
            self.assertLessEqual(c["score"], 100.0)
            self.assertGreater(c["weight"], 0.0)
        self.assertEqual(len(r["events"]), len([e for e in r["events"] if e["start"] < e["end"]]))
        for e in r["events"]:
            self.assertEqual(len(e["time_range"]), 2)
            self.assertLess(e["time_range"][0], e["time_range"][1])
            self.assertTrue(e.get("detail"))


if __name__ == "__main__":
    unittest.main()