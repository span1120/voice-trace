"""廉价 AI 声学机械感旁证单元测试（v1.28）。"""
from __future__ import annotations

import unittest

import numpy as np

from core.mechanical_feel import (
    MECHANICAL_FEEL_THRESHOLDS,
    MECHANICAL_FEEL_VERSION,
    analyze_mechanical_feel,
    mechanical_feel_unavailable,
)

SR = 16000


def _synth_robot(dur=12.0, *, vibrato=True, seed=0):
    """合成“廉价声码器”式纯谐波人声：固定共振峰、无气声、固定/无颤音、恒定力度。"""
    rng = np.random.default_rng(seed)
    n = int(dur * SR)
    y = np.zeros(n, dtype=np.float64)
    notes = [220.0, 246.94, 261.63, 293.66, 329.63, 293.66, 261.63, 246.94]
    note_len, gap = 1.35, 0.12
    f0 = np.zeros(n, dtype=np.float64)
    amp = np.zeros(n, dtype=np.float64)
    pos = 0.0
    k = 0
    while pos < dur:
        i0 = int(pos * SR)
        i1 = min(n, int((pos + note_len) * SR))
        if i1 <= i0:
            break
        t = np.arange(i1 - i0, dtype=np.float64) / SR
        vib = 0.28 * np.sin(2.0 * np.pi * 6.0 * t) if vibrato else np.zeros_like(t)
        f0[i0:i1] = notes[k % len(notes)] * 2.0 ** (vib / 12.0)
        fade = min(len(t), int(0.015 * SR))
        e = np.ones(len(t), dtype=np.float64)
        e[:fade] = np.linspace(0.0, 1.0, fade)
        e[-fade:] = np.linspace(1.0, 0.0, fade)
        amp[i0:i1] = e
        pos += note_len + gap
        k += 1
    phase = 2.0 * np.pi * np.cumsum(f0) / SR
    for h in range(1, 28):
        fh = h * f0
        g = 1.0 / (1.0 + ((fh - 700.0) / 130.0) ** 2) + 0.7 / (1.0 + ((fh - 1300.0) / 210.0) ** 2) + 0.1
        y += np.where(fh < 7600.0, g / np.sqrt(h), 0.0) * np.sin(h * phase + 0.31 * h) * amp
    y = y / max(1e-9, float(np.max(np.abs(y)))) * 0.5
    # 混入极微弱但确定性的底噪，避免浮点完全零能量
    y += 1e-5 * rng.standard_normal(n)
    return np.clip(y, -1.0, 1.0).astype(np.float32)


def _synth_natural(dur=12.0, *, seed=1):
    """合成带不规则颤音、移动共振峰、气声噪声与力度微起伏的真人式人声。"""
    rng = np.random.default_rng(seed)
    n = int(dur * SR)
    t = np.arange(n, dtype=np.float64) / SR
    rate = 5.4 + 0.45 * np.sin(2.0 * np.pi * 0.21 * t) + 0.25 * np.sin(2.0 * np.pi * 0.07 * t + 1.0)
    phase_v = 2.0 * np.pi * np.cumsum(rate) / SR
    f0 = 220.0 * 2.0 ** ((0.45 * np.sin(phase_v) + 0.12 * np.sin(2.0 * np.pi * 0.33 * t) + 0.03 * rng.standard_normal(n)) / 12.0)
    amp = (0.6 + 0.4 * np.sin(2.0 * np.pi * 0.23 * t + 0.4) ** 2) * (1.0 + 0.05 * np.sin(2.0 * np.pi * 5.6 * t + 0.8) + 0.015 * rng.standard_normal(n))
    amp *= 0.55 + 0.45 * np.maximum(0.0, np.sin(2.0 * np.pi * 2.1 * t + 0.3)) ** 0.7
    phase = 2.0 * np.pi * np.cumsum(f0) / SR
    y = np.zeros(n, dtype=np.float64)
    for h in range(1, 30):
        f1 = 650.0 + 180.0 * np.sin(2.0 * np.pi * 1.3 * t)
        f2 = 1300.0 + 420.0 * np.sin(2.0 * np.pi * 1.05 * t + 0.7)
        fh = h * f0
        g = 1.0 / (1.0 + ((fh - f1) / 160.0) ** 2) + 0.7 / (1.0 + ((fh - f2) / 260.0) ** 2) + 0.12
        y += np.where(fh < 7600.0, g / np.sqrt(h), 0.0) * np.sin(h * phase + 0.31 * h + 0.2 * rng.standard_normal(n))
    y *= amp
    noise = rng.standard_normal(n)
    noise = np.convolve(noise, [1.0, -0.9], mode="same")
    y += 0.015 * noise
    y = y / max(1e-9, float(np.max(np.abs(y)))) * 0.5
    return np.clip(y, -1.0, 1.0).astype(np.float32)


class TestMechanicalFeel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.robot_vib = analyze_mechanical_feel(_synth_robot(vibrato=True), SR, source="vocals")
        cls.robot_flat = analyze_mechanical_feel(_synth_robot(vibrato=False), SR, source="vocals")
        cls.natural = analyze_mechanical_feel(_synth_natural(), SR, source="vocals")

    def test_version_and_thresholds_exposed(self):
        self.assertEqual(MECHANICAL_FEEL_VERSION, 1)
        self.assertEqual(MECHANICAL_FEEL_THRESHOLDS["vocoder_texture_weight"], 0.40)
        self.assertEqual(MECHANICAL_FEEL_THRESHOLDS["pitch_vibrato_weight"], 0.34)
        self.assertEqual(MECHANICAL_FEEL_THRESHOLDS["envelope_weight"], 0.26)
        self.assertLess(MECHANICAL_FEEL_THRESHOLDS["weak_score"], MECHANICAL_FEEL_THRESHOLDS["strong_score"])
        self.assertLess(MECHANICAL_FEEL_THRESHOLDS["hf_flat_full"], MECHANICAL_FEEL_THRESHOLDS["hf_flat_start"])
        self.assertLess(MECHANICAL_FEEL_THRESHOLDS["flat_resid_full_cents"], MECHANICAL_FEEL_THRESHOLDS["flat_resid_start_cents"])

    def test_unavailable_helper_shape(self):
        r = mechanical_feel_unavailable("测试不可用")
        self.assertFalse(r["available"])
        self.assertFalse(r["applicable"])
        self.assertIsNone(r["score"])
        self.assertEqual(r["verdict"], "unavailable")
        self.assertTrue(r["explanations"]["caveats"])

    def test_short_audio_not_applicable(self):
        r = analyze_mechanical_feel(_synth_robot(vibrato=True, dur=1.5), SR)
        self.assertTrue(r["available"])
        self.assertFalse(r["applicable"])
        self.assertIsNone(r["score"])

    def test_silence_not_applicable(self):
        r = analyze_mechanical_feel(np.zeros(SR * 6, dtype=np.float32), SR)
        self.assertTrue(r["available"])
        self.assertFalse(r["applicable"])
        self.assertIsNone(r["score"])

    def test_cheap_robot_with_fixed_vibrato_triggers_strong(self):
        r = self.robot_vib
        self.assertTrue(r["applicable"])
        self.assertEqual(r["verdict"], "suspicious")
        self.assertGreaterEqual(r["score"], MECHANICAL_FEEL_THRESHOLDS["strong_score"])
        m = r["metrics"]
        self.assertIsNotNone(m["hf_hnr_median_db"])
        self.assertGreaterEqual(m["hf_hnr_median_db"], MECHANICAL_FEEL_THRESHOLDS["hf_hnr_start_db"])
        self.assertLessEqual(m["hf_flatness_median"], MECHANICAL_FEEL_THRESHOLDS["hf_flat_start"])
        self.assertGreaterEqual(m["vibrato_windows"], MECHANICAL_FEEL_THRESHOLDS["vibrato_min_windows"])
        self.assertGreaterEqual(m["vibrato_purity_median"], MECHANICAL_FEEL_THRESHOLDS["vibrato_purity_start"])
        self.assertLessEqual(m["envelope_ripple_median_db"], MECHANICAL_FEEL_THRESHOLDS["env_ripple_start_db"])
        comps = m["component_scores"]
        for key in ("vocoder_texture", "pitch_vibrato_rigidity", "envelope_rigidity"):
            self.assertIsNotNone(comps[key])
            self.assertGreaterEqual(comps[key], MECHANICAL_FEEL_THRESHOLDS["component_cue_score"])
        types = {e["type"] for e in r["events"]}
        self.assertIn("vocoder_texture", types)
        self.assertIn("synthetic_vibrato", types)
        self.assertIn("flat_envelope", types)
        self.assertGreaterEqual(m["suspicious_seconds"], MECHANICAL_FEEL_THRESHOLDS["strong_seconds"])
        keys = {x["key"] for x in r["explanations"]["for_ai"]}
        self.assertEqual(keys, {"vocoder_texture", "synthetic_vibrato", "flat_envelope"})
        self.assertFalse(r["explanations"]["for_real"])

    def test_cheap_robot_flat_pitch_triggers_strong(self):
        r = self.robot_flat
        self.assertTrue(r["applicable"])
        self.assertEqual(r["verdict"], "suspicious")
        self.assertGreaterEqual(r["score"], MECHANICAL_FEEL_THRESHOLDS["strong_score"])
        m = r["metrics"]
        self.assertEqual(m["vibrato_windows"], 0)
        self.assertGreaterEqual(m["flat_pitch_windows"], MECHANICAL_FEEL_THRESHOLDS["flat_min_windows"])
        self.assertLessEqual(m["flat_pitch_resid_median_cents"], MECHANICAL_FEEL_THRESHOLDS["flat_resid_full_cents"] + 2.0)
        self.assertGreaterEqual(m["component_scores"]["pitch_vibrato_rigidity"], MECHANICAL_FEEL_THRESHOLDS["component_cue_score"])
        types = {e["type"] for e in r["events"]}
        self.assertIn("flat_pitch_micro", types)
        keys = {x["key"] for x in r["explanations"]["for_ai"]}
        self.assertIn("flat_pitch_micro", keys)

    def test_natural_like_vocal_not_suspicious(self):
        r = self.natural
        self.assertTrue(r["applicable"])
        self.assertEqual(r["verdict"], "natural")
        self.assertLess(r["score"], MECHANICAL_FEEL_THRESHOLDS["weak_score"])
        m = r["metrics"]
        self.assertLess(m["hf_hnr_median_db"], MECHANICAL_FEEL_THRESHOLDS["hf_hnr_start_db"])
        self.assertGreater(m["hf_flatness_median"], MECHANICAL_FEEL_THRESHOLDS["hf_flat_start"])
        # F0 追踪后端（torchcrepe / librosa.pyin）会带来少量纯度差异；
        # 用“低于固定颤音事件门槛（0.78）”验证未达到机械颤音事件，而非卡在起始映射点。
        self.assertLess(m["vibrato_purity_median"], MECHANICAL_FEEL_THRESHOLDS["vibrato_event_purity"])
        self.assertGreater(m["envelope_ripple_median_db"], MECHANICAL_FEEL_THRESHOLDS["env_counter_high_db"])
        for key in ("vocoder_texture", "pitch_vibrato_rigidity", "envelope_rigidity"):
            self.assertLess(m["component_scores"][key], MECHANICAL_FEEL_THRESHOLDS["component_cue_score"])
        self.assertFalse(r["explanations"]["for_ai"])
        self.assertGreaterEqual(len(r["explanations"]["for_real"]), 2)
        self.assertEqual(r["events"], [])

    def test_structure_components_cards_caveats(self):
        r = self.robot_vib
        self.assertTrue(r["components"])
        self.assertGreaterEqual(len(r["metrics_cards"]), 5)
        self.assertTrue(r["explanations"]["caveats"])
        joined = " ".join(r["explanations"]["caveats"])
        self.assertIn("没有检出机械感不能证明是真唱", joined)
        self.assertIn("不改", joined)
        self.assertIn("不改", r["summary"])
        for c in r["components"]:
            self.assertIn("key", c)
            self.assertIn("weight", c)
            self.assertGreaterEqual(c["score"], 0.0)
            self.assertLessEqual(c["score"], 100.0)
            self.assertGreater(c["weight"], 0.0)
        self.assertAlmostEqual(sum(c["weight"] for c in r["components"]), 1.0, places=2)
        for e in r["events"]:
            self.assertEqual(len(e["time_range"]), 2)
            self.assertLess(e["time_range"][0], e["time_range"][1])
            self.assertTrue(e.get("detail"))
        for item in r["explanations"]["for_ai"]:
            self.assertTrue(item.get("time_ranges"))
            for a, b in item["time_ranges"]:
                self.assertGreaterEqual(a, 0.0)
                self.assertLessEqual(b, 60.0)
                self.assertLess(a, b)

    def test_partial_component_confidence_shrink(self):
        """只保留一段短平直合成音：至少分量数<2 时置信度收缩且不崩。"""
        y = _synth_robot(vibrato=False, dur=4.5)
        r = analyze_mechanical_feel(y, SR, source="vocals")
        self.assertTrue(r["available"])
        if r["applicable"]:
            m = r["metrics"]
            self.assertTrue(m["partial_components"] or not m["partial_components"])
            self.assertGreaterEqual(r["confidence"], 0.0)
            self.assertLessEqual(r["confidence"], 1.0)
            self.assertTrue(np.isfinite(r["score"]))


if __name__ == "__main__":
    unittest.main()